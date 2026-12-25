"""Numerical accuracy & ULP decision-flip tests for Layer 0 stats_math."""

from __future__ import annotations

import math

import pytest

from manusift_primitives.stats_math import (
    _reg_gamma_q,
    _reg_inc_beta,
    benford_analyze,
    chi2_sf,
    debit_check,
    extract_statcheck_hits,
    f_sf,
    grim_consistent,
    grimmer_exact_consistent,
    grimmer_sd_max,
    grimmer_sd_possible,
    iqr_outlier_fraction,
    k_over_n_check,
    last_digit_round_bias,
    normal_sf,
    or_ci_check,
    pearson_r_p_value,
    recompute_stat,
    robust_z_scores,
    t_sf_two_tailed,
    ulp_rounding_interval,
)


def test_special_functions_and_distribution_survival_accuracy() -> None:
    # Normal survival: 1-tailed and 2-tailed
    assert normal_sf(0.0) == pytest.approx(0.5, abs=1e-12)
    assert normal_sf(1.959963984540054) == pytest.approx(0.025, abs=1e-10)
    assert normal_sf(-1.959963984540054) == pytest.approx(0.975, abs=1e-10)
    assert normal_sf(1.959963984540054, two_tailed=True) == pytest.approx(0.05, abs=1e-10)
    assert normal_sf(2.5758293035489004, two_tailed=True) == pytest.approx(0.01, abs=1e-10)

    # Chi-square survival (series branch + continued-fraction branch)
    assert chi2_sf(0.0, 4) == 1.0
    assert chi2_sf(3.841458820694124, 1) == pytest.approx(0.05, abs=1e-9)
    assert chi2_sf(5.991464547107979, 2) == pytest.approx(0.05, abs=1e-9)
    assert chi2_sf(15.50731305586545, 8) == pytest.approx(0.05, abs=1e-9)
    expected_chi2_05_10 = math.exp(-0.25) * sum(0.25**k / math.factorial(k) for k in range(5))
    assert chi2_sf(0.5, 10) == pytest.approx(expected_chi2_05_10, abs=1e-12)  # series branch
    assert _reg_gamma_q(1.0, 2.0) == pytest.approx(math.exp(-2.0), abs=1e-12)

    # Regularized incomplete beta identities
    assert _reg_inc_beta(2.0, 3.0, 0.0) == 0.0
    assert _reg_inc_beta(2.0, 3.0, 1.0) == 1.0
    assert _reg_inc_beta(2.0, 2.0, 0.5) == pytest.approx(0.5, abs=1e-12)
    # I_x(2, 1) = x^2
    assert _reg_inc_beta(2.0, 1.0, 0.3) == pytest.approx(0.09, abs=1e-12)

    # Student's t two-tailed
    assert t_sf_two_tailed(0.0, 10) == pytest.approx(1.0, abs=1e-12)
    assert t_sf_two_tailed(2.0859634472658364, 20) == pytest.approx(0.05, abs=1e-9)
    assert t_sf_two_tailed(12.706204736432095, 1) == pytest.approx(0.05, abs=1e-8)

    # F survival
    assert f_sf(0.0, 2, 20) == 1.0
    assert f_sf(3.492828476735632, 2, 20) == pytest.approx(0.05, abs=1e-9)
    assert f_sf(4.351243503329285, 1, 20) == pytest.approx(0.05, abs=1e-9)
    # F(1, df) == t(df)^2
    assert f_sf(2.5**2, 1, 18) == pytest.approx(t_sf_two_tailed(2.5, 18), abs=1e-10)

    # Pearson r p-value
    assert pearson_r_p_value(0.0, 20) == pytest.approx(1.0, abs=1e-12)
    assert pearson_r_p_value(1.0, 20) == 0.0
    r_val = 0.422733
    t_equiv = r_val * math.sqrt(20 / (1.0 - r_val * r_val))
    assert pearson_r_p_value(r_val, 20) == pytest.approx(t_sf_two_tailed(t_equiv, 20), abs=1e-10)


def test_ulp_rounding_interval() -> None:
    lo, hi = ulp_rounding_interval(2.15, decimals=2)
    assert lo == pytest.approx(2.145, abs=1e-12)
    assert hi == pytest.approx(2.155, abs=1e-12)

    lo_c, hi_c = ulp_rounding_interval(0.002, decimals=2, lower_bound=0.0, upper_bound=1.0)
    assert lo_c == 0.0
    assert hi_c == pytest.approx(0.007, abs=1e-12)


def test_grim_grimmer_debit_k_over_n_and_or_ci() -> None:
    # GRIM: n=10 integer scores cannot have mean=5.15 (sum=51.5)
    assert grim_consistent(5.10, 10, decimals=2) is True
    assert grim_consistent(5.15, 10, decimals=2) is False
    assert grim_consistent(5.15, 10, decimals=2, n_items=2) is True

    # GRIMMER: n=10, sum=50 (mean=5.00), actual sample [4,4,4,4,4,6,6,6,6,6] -> SD = sqrt(10/9) = 1.05409
    assert grimmer_exact_consistent(5.00, 1.05, 10, decimals_mean=2, decimals_sd=2) is True
    # Parity/achievability failure: n=10, mean=5.00, sd=0.10 -> (n-1)*sd^2 = 0.09 -> SS=250.09 (no integer SS >= 250 with even parity except 250 which gives sd=0)
    assert grimmer_exact_consistent(5.00, 0.10, 10, decimals_mean=2, decimals_sd=2) is False
    assert grimmer_sd_max(5.0, 10, 1.0, 7.0) == pytest.approx(math.sqrt(8.0 * 10 / 9), abs=1e-9)
    assert grimmer_sd_possible(5.0, 5.0, 10, lo=1, hi=7) is False

    # DEBIT: binary data with prop=0.40, n=50 -> expected SD = sqrt(0.24 * 50/49) = 0.49487
    ok_debit = debit_check(0.40, 0.49, 50, prop_dec=2, sd_dec=2)
    assert ok_debit["consistent"] is True
    bad_debit = debit_check(0.40, 0.25, 50, prop_dec=2, sd_dec=2)
    assert bad_debit["consistent"] is False

    # k_over_n
    ok_pct = k_over_n_check(7, 23, 30.4, decimals=1)
    assert ok_pct["consistent"] is True
    bad_pct = k_over_n_check(7, 23, 35.0, decimals=1)
    assert bad_pct["consistent"] is False

    # OR_CI: consistent symmetric CI vs asymmetric/decision-error CI
    ok_or = or_ci_check(1.50, 1.10, 2.05, reported_p=0.011)
    assert ok_or["valid"] is True
    assert ok_or["bracket_valid"] is True
    assert ok_or["log_symmetric"] is True
    assert ok_or["decision_error"] is False

    bad_or = or_ci_check(2.00, 1.40, 2.86, reported_p=0.25)
    assert bad_or["decision_error"] is True
    assert bad_or["consistent_with_rounding"] is False


def test_recompute_stat_all_10_types_and_decision_flips() -> None:
    # 1. z
    r_z_ok = recompute_stat("z", 1.96, reported_p=0.05)
    assert r_z_ok["valid"] is True
    assert r_z_ok["consistent_with_rounding"] is True
    assert r_z_ok["decision_error"] is False

    # Decision flip: non-significant z=1.50 (p=0.1336) reported as p=0.03
    r_z_flip = recompute_stat("z", 1.50, reported_p=0.03)
    assert r_z_flip["consistent_with_rounding"] is False
    assert r_z_flip["decision_error"] is True
    assert r_z_flip["decision_error_at_0_05"] is True

    # 2. t (both directions of decision error)
    r_t_ok = recompute_stat("t", 2.09, df=20, reported_p=0.0496)
    assert r_t_ok["consistent_with_rounding"] is True
    assert r_t_ok["decision_error"] is False

    # Reported significant (p=0.04) when t(20)=1.80 -> p=0.087
    r_t_flip_sig = recompute_stat("t", 1.80, df=20, reported_p=0.04)
    assert r_t_flip_sig["decision_error"] is True

    # Reported non-significant (p=0.08) when t(20)=2.50 -> p=0.021
    r_t_flip_nonsig = recompute_stat("t", 2.50, df=20, reported_p=0.08)
    assert r_t_flip_nonsig["decision_error"] is True

    # p_zero_error: p = 0.000
    r_pzero = recompute_stat("t", 4.50, df=30, reported_p=0.0, p_decimals=3)
    assert r_pzero["p_zero_error"] is True
    assert r_pzero["consistent_with_rounding"] is False

    # Inequality p_op
    r_lt_flip = recompute_stat("t", 1.50, df=20, reported_p=0.05, p_op="<")
    assert r_lt_flip["consistent_with_rounding"] is False
    assert r_lt_flip["decision_error"] is True

    # 3. F
    r_f = recompute_stat("F", 3.49, df=2, df2=20, reported_p=0.05)
    assert r_f["valid"] is True
    assert r_f["consistent_with_rounding"] is True
    r_f_flip = recompute_stat("F", 1.20, df=2, df2=20, reported_p=0.02)
    assert r_f_flip["decision_error"] is True

    # 4. r
    r_r = recompute_stat("r", 0.50, n=22, reported_p=0.018)
    assert r_r["valid"] is True
    assert r_r["df"] == 20.0
    assert r_r["consistent_with_rounding"] is True

    # 5. chi2
    r_chi2 = recompute_stat("chi2", 3.84, df=1, reported_p=0.05)
    assert r_chi2["valid"] is True
    assert r_chi2["consistent_with_rounding"] is True
    r_chi2_flip = recompute_stat("chi2", 1.00, df=1, reported_p=0.01)
    assert r_chi2_flip["decision_error"] is True

    # 6. OR_CI
    r_or = recompute_stat("OR_CI", 1.50, ci_low=1.10, ci_high=2.05, reported_p=0.011)
    assert r_or["valid"] is True
    assert r_or["decision_error"] is False

    # 7. GRIM
    r_grim = recompute_stat("GRIM", 5.15, n=10, decimals=2)
    assert r_grim["valid"] is True
    assert r_grim["consistent"] is False

    # 8. GRIMMER
    r_grimmer_ok = recompute_stat("GRIMMER", 5.00, sd=1.05, n=10, decimals=2, decimals_sd=2)
    assert r_grimmer_ok["valid"] is True
    assert r_grimmer_ok["consistent"] is True
    r_grimmer_bad = recompute_stat("GRIMMER", 5.00, sd=0.10, n=10, decimals=2, decimals_sd=2)
    assert r_grimmer_bad["consistent"] is False

    # 9. DEBIT
    r_debit = recompute_stat("DEBIT", 0.40, sd=0.25, n=50, decimals=2, decimals_sd=2)
    assert r_debit["valid"] is True
    assert r_debit["consistent"] is False

    # 10. k_over_n
    r_kn = recompute_stat("k_over_n", 30.4, k=7, n=23, decimals=1)
    assert r_kn["valid"] is True
    assert r_kn["consistent"] is True

    # Unsupported / invalid inputs fail cleanly
    assert recompute_stat("unknown_test", 1.0)["valid"] is False
    assert recompute_stat("t", 2.0, df=0)["valid"] is False
    assert recompute_stat("chi2", -1.0, df=2)["valid"] is False
    assert recompute_stat("t", 2.0, df=10, reported_p=1.5)["valid"] is False


def test_statcheck_benford_and_robust_helpers() -> None:
    hits = extract_statcheck_hits(
        "Group A differed significantly, t(20) = 1.50, p = 0.02, while F(2, 20) = 3.49, p = 0.05."
    )
    assert len(hits) == 2
    t_hit = next(h for h in hits if h["stat"] == "t")
    assert t_hit["inconsistent"] is True
    assert t_hit["decision_error"] is True

    ben = benford_analyze([1.2, 2.3, 3.4, 15.0, 18.0, 42.0, 81.0, 120.0, 199.0])
    assert ben["n"] == 9
    assert 0.0 <= ben["pvalue"] <= 1.0

    ld = last_digit_round_bias([10, 15, 20, 25, 30, 35, 40, 45, 50, 55])
    assert ld["round_ratio"] == 1.0
    assert "last_digit_round_bias" in ld["flags"]

    rz = robust_z_scores([10.0, 11.0, 12.0, 13.0, 100.0])
    assert abs(rz[-1]) > 3.5

    iqr = iqr_outlier_fraction([1, 2, 3, 4, 5, 6, 7, 100])
    assert iqr["n_outliers"] == 1
