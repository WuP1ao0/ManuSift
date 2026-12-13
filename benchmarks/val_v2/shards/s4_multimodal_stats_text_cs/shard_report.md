# Shard S4 Report — s4_multimodal_stats_text_cs

- Cohort: `multimodal_non_excel` (non-Excel paired symmetry: no companion Excel on either side)
- Pairs: **18/18** positives + negatives
- Modality targets {'stats_inconsistency': 8, 'text_papermill': 6, 'citation_metadata': 4} -> achieved {'stats_inconsistency': 8, 'citation_metadata': 4, 'text_papermill': 6}
- Domain achieved {'cs_ai_eng': 4, 'clinical_epi': 7, 'psych_econ_social': 5, 'biomedical_life': 2} (mins {'psych_econ_social': 5, 'cs_ai_eng': 4})
- Journal counts {'Cureus': 4, 'PLoS ONE': 5, 'PLoS Medicine': 1, 'Frontiers in Psychiatry': 1, 'Biology': 1, 'Energies': 1, 'PLoS Genetics': 1, 'World Electric Vehicle Journal': 2, 'Frontiers in Oncology': 1, 'Journal of Clinical Medicine': 1} (cap <=6 = 35% of 18)
- Match tiers {'1': 18}; positives watermark-stripped 5, natural 13
- Funnel counters: {'pool_total': 1500, 'excluded_author_overlap': 188, 'no_openalex': 3, 'eligible_candidates': 1309, 'eligible_oa_retracted': 1309, 'pos_pdf_fail': 348, 'pairs_committed': 18, 'quota_or_cap_skip': 1}

| pair_id | pos_doi | neg_doi | modality | domain | tier | pos_year | neg_year |
|---|---|---|---|---|---|---|---|
| S4_P001 | 10.7759/cureus.36796 | 10.7759/cureus.39238 | stats_inconsistency | cs_ai_eng | 1 | 2023 | 2023 |
| S4_P002 | 10.7759/cureus.52054 | 10.7759/cureus.39305 | stats_inconsistency | clinical_epi | 1 | 2024 | 2023 |
| S4_P003 | 10.1371/journal.pone.0230828 | 10.1371/journal.pone.0239490 | citation_metadata | psych_econ_social | 1 | 2020 | 2020 |
| S4_P004 | 10.1371/journal.pmed.1001214 | 10.1371/journal.pmed.1001547 | stats_inconsistency | clinical_epi | 1 | 2012 | 2013 |
| S4_P005 | 10.3389/fpsyt.2024.1292432 | 10.3389/fpsyt.2023.1134780 | citation_metadata | psych_econ_social | 1 | 2024 | 2023 |
| S4_P006 | 10.3390/biology11111606 | 10.3390/biology11010046 | citation_metadata | psych_econ_social | 1 | 2022 | 2021 |
| S4_P007 | 10.3390/en16052337 | 10.3390/en15030674 | text_papermill | cs_ai_eng | 1 | 2023 | 2022 |
| S4_P008 | 10.7759/cureus.83743 | 10.7759/cureus.67595 | stats_inconsistency | clinical_epi | 1 | 2025 | 2024 |
| S4_P009 | 10.1371/journal.pone.0051549 | 10.1371/journal.pone.0019379 | stats_inconsistency | clinical_epi | 1 | 2012 | 2011 |
| S4_P010 | 10.1371/journal.pone.0260653 | 10.1371/journal.pone.0232391 | citation_metadata | psych_econ_social | 1 | 2021 | 2020 |
| S4_P011 | 10.1371/journal.pgen.1004792 | 10.1371/journal.pgen.1003777 | stats_inconsistency | biomedical_life | 1 | 2014 | 2013 |
| S4_P012 | 10.7759/cureus.4639 | 10.7759/cureus.9349 | text_papermill | psych_econ_social | 1 | 2019 | 2020 |
| S4_P013 | 10.3390/wevj7020287 | 10.3390/wevj7030447 | text_papermill | cs_ai_eng | 1 | 2015 | 2015 |
| S4_P014 | 10.3389/fonc.2023.1253873 | 10.3389/fonc.2024.1400341 | text_papermill | clinical_epi | 1 | 2024 | 2024 |
| S4_P015 | 10.3390/wevj7040489 | 10.3390/wevj7010041 | text_papermill | cs_ai_eng | 1 | 2015 | 2015 |
| S4_P016 | 10.1371/journal.pone.0032853 | 10.1371/journal.pone.0021800 | stats_inconsistency | clinical_epi | 1 | 2012 | 2011 |
| S4_P017 | 10.1371/journal.pone.0035453 | 10.1371/journal.pone.0035671 | stats_inconsistency | biomedical_life | 1 | 2012 | 2012 |
| S4_P018 | 10.3390/jcm5100085 | 10.3390/jcm6110099 | text_papermill | clinical_epi | 1 | 2016 | 2017 |

Virgin benchmark: manusift-core/backend screening was NOT run on val_v2.
