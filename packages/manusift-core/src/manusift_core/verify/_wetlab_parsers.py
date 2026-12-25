"""Input format parsers for wet-lab protocol static linting (Autoprotocol, LabOP, Protocols.io, prose).

Pure stdlib + Layer 0 path guards (``existing_file_path``); zero eager heavy imports.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

from ..contracts import ParsedDoc
from ._wetlab_units import (
    RRID_TOKEN_RE,
    _classify_reagent_kind,
    _coerce_quantity_str,
    _ContainerSpec,
    _local_ld_name,
    _parse_duration_s,
    _parse_spin_speed,
    _parse_temperature_c,
    _parse_volume_ul,
    _ParsedProtocol,
    _ProtocolStep,
    _ReagentMention,
    _resolve_container_capacity_ul,
    _split_well_ref,
    _strip_html,
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])|\n+")


def _load_source(
    protocol_source: str | Path | Mapping[str, Any] | ParsedDoc,
) -> tuple[str | dict[str, Any] | ParsedDoc, str]:
    """Resolve file path, JSON string, dict, or ParsedDoc without unsafe path probes."""
    if isinstance(protocol_source, ParsedDoc):
        return protocol_source, protocol_source.source_path
    if isinstance(protocol_source, Mapping):
        return dict(protocol_source), str(protocol_source.get("source_path") or "")

    source_path = ""
    raw_str = str(protocol_source)
    stripped = raw_str.lstrip()

    is_path_candidate = isinstance(protocol_source, Path) or (
        "\n" not in raw_str and len(raw_str) < 4096 and not stripped.startswith(("{", "["))
    )
    if is_path_candidate:
        fp = existing_file_path(protocol_source)
        if fp is not None:
            source_path = str(fp)
            raw_str = fp.read_text(encoding="utf-8")
            stripped = raw_str.lstrip()

    if stripped.startswith(("{", "[")):
        try:
            parsed_json = json.loads(raw_str)
            if isinstance(parsed_json, dict):
                return parsed_json, source_path
            if isinstance(parsed_json, list):
                return {"@graph": parsed_json}, source_path
        except json.JSONDecodeError:
            pass

    return raw_str, source_path


def _detect_protocol_format(payload: str | dict[str, Any] | ParsedDoc) -> str:
    if isinstance(payload, (ParsedDoc, str)) or not isinstance(payload, dict):
        return "prose"

    if isinstance(payload.get("text_blocks"), list) and (
        "trace_id" in payload or "source_path" in payload
    ):
        return "prose"

    if isinstance(payload.get("instructions"), list) and (
        "refs" in payload
        or any(
            isinstance(ins, dict)
            and str(ins.get("op") or "").lower()
            in {"pipette", "dispense", "incubate", "spin", "thermocycle", "transfer", "mix"}
            for ins in payload["instructions"]
        )
    ):
        return "autoprotocol"

    if any(k in payload for k in ("@context", "@graph", "@type")):
        return "labop"
    if _local_ld_name(payload.get("type")) in (
        "Protocol",
        "Activity",
        "Primitive",
        "CallBehaviorAction",
    ):
        return "labop"
    if isinstance(payload.get("activities"), list) or (
        isinstance(payload.get("nodes"), list) and isinstance(payload.get("parameters"), list)
    ):
        return "labop"

    inner = payload.get("protocol") if isinstance(payload.get("protocol"), dict) else payload
    if isinstance(inner.get("steps"), list) and (
        any(k in inner for k in ("materials", "reagents", "guidelines", "title", "doi"))
        or "protocol" in payload
    ):
        return "protocols_io"

    return "prose"


def _parse_autoprotocol(data: dict[str, Any]) -> _ParsedProtocol:
    title = str(data.get("title") or data.get("name") or "Autoprotocol")
    parsed = _ParsedProtocol(protocol_format="autoprotocol", title=title)
    for meta_key in ("title", "name", "description", "notes", "guidelines"):
        val = data.get(meta_key)
        if isinstance(val, str) and val.strip():
            parsed.text_fragments.append(val.strip())

    refs = data.get("refs")
    if isinstance(refs, Mapping):
        for ref_name in sorted(refs):
            spec = refs[ref_name]
            if not isinstance(spec, Mapping):
                continue
            raw_ctype = spec.get("new") or spec.get("type") or spec.get("container_type") or ""
            canon_type, cap_ul = _resolve_container_capacity_ul(str(raw_ctype))
            parsed.containers[str(ref_name)] = _ContainerSpec(
                name=str(ref_name),
                container_type=canon_type or str(raw_ctype),
                max_well_volume_ul=cap_ul,
                anchor=f"refs.{ref_name}",
            )
            reagent_name = spec.get("reagent") or spec.get("cell_line") or spec.get("description")
            if reagent_name:
                kind = (
                    "cell_line"
                    if spec.get("cell_line")
                    else _classify_reagent_kind(str(reagent_name))
                )
                rrid = str(spec["rrid"]).strip() if spec.get("rrid") else None
                parsed.reagents.append(
                    _ReagentMention(
                        name=str(reagent_name),
                        kind=kind,
                        rrid=rrid,
                        catalog=str(spec["catalog"]) if spec.get("catalog") else None,
                        vendor=str(spec["vendor"]) if spec.get("vendor") else None,
                        anchor=f"refs.{ref_name}",
                    )
                )
                parsed.text_fragments.append(f"{reagent_name} {rrid or ''}".strip())

    instructions = data.get("instructions")
    if not isinstance(instructions, list):
        return parsed

    for idx, ins in enumerate(instructions):
        if not isinstance(ins, Mapping):
            continue
        op = str(ins.get("op") or "step").strip().lower()
        anchor = f"instructions[{idx}]"
        step_id = f"ins_{idx}"

        if op in ("pipette", "transfer"):
            transfers: list[dict[str, Any]] = []
            groups = ins.get("groups")
            if isinstance(groups, list):
                for g_idx, grp in enumerate(groups):
                    if not isinstance(grp, Mapping):
                        continue
                    for t_idx, tr in enumerate(grp.get("transfer") or ()):
                        if isinstance(tr, Mapping):
                            transfers.append(
                                {
                                    "from": str(tr.get("from") or ""),
                                    "to": str(tr.get("to") or ""),
                                    "volume": tr.get("volume"),
                                    "volume_ul": _parse_volume_ul(tr.get("volume")),
                                    "anchor": f"{anchor}.groups[{g_idx}].transfer[{t_idx}]",
                                }
                            )
                    dist = grp.get("distribute")
                    if isinstance(dist, Mapping):
                        src = str(dist.get("from") or "")
                        for d_idx, dst in enumerate(dist.get("to") or ()):
                            if isinstance(dst, Mapping):
                                transfers.append(
                                    {
                                        "from": src,
                                        "to": str(dst.get("well") or dst.get("to") or ""),
                                        "volume": dst.get("volume"),
                                        "volume_ul": _parse_volume_ul(dst.get("volume")),
                                        "anchor": f"{anchor}.groups[{g_idx}].distribute.to[{d_idx}]",
                                    }
                                )
                    cons = grp.get("consolidate")
                    if isinstance(cons, Mapping):
                        dst_well = str(cons.get("to") or "")
                        for c_idx, src_item in enumerate(cons.get("from") or ()):
                            if isinstance(src_item, Mapping):
                                transfers.append(
                                    {
                                        "from": str(src_item.get("well") or ""),
                                        "to": dst_well,
                                        "volume": src_item.get("volume"),
                                        "volume_ul": _parse_volume_ul(src_item.get("volume")),
                                        "anchor": f"{anchor}.groups[{g_idx}].consolidate.from[{c_idx}]",
                                    }
                                )
            elif ins.get("to") and ins.get("volume") is not None:
                transfers.append(
                    {
                        "from": str(ins.get("from") or ""),
                        "to": str(ins.get("to") or ""),
                        "volume": ins.get("volume"),
                        "volume_ul": _parse_volume_ul(ins.get("volume")),
                        "anchor": anchor,
                    }
                )
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="pipette",
                    text=f"pipette {len(transfers)} transfer(s)",
                    params={"transfers": transfers},
                )
            )

        elif op == "dispense":
            obj = str(ins.get("object") or "")
            reagent = str(ins.get("reagent") or "")
            dispenses: list[dict[str, Any]] = []
            cols = ins.get("columns")
            if isinstance(cols, list):
                for c_idx, col in enumerate(cols):
                    if isinstance(col, Mapping):
                        dispenses.append(
                            {
                                "container": obj,
                                "well": f"col_{col.get('column', c_idx)}",
                                "volume": col.get("volume"),
                                "volume_ul": _parse_volume_ul(col.get("volume")),
                                "anchor": f"{anchor}.columns[{c_idx}]",
                            }
                        )
            elif ins.get("volume") is not None:
                dispenses.append(
                    {
                        "container": obj,
                        "well": str(ins.get("well") or "0"),
                        "volume": ins.get("volume"),
                        "volume_ul": _parse_volume_ul(ins.get("volume")),
                        "anchor": anchor,
                    }
                )
            if reagent:
                parsed.reagents.append(
                    _ReagentMention(
                        name=reagent,
                        kind=_classify_reagent_kind(reagent),
                        rrid=str(ins["rrid"]).strip() if ins.get("rrid") else None,
                        catalog=None,
                        vendor=None,
                        anchor=anchor,
                    )
                )
                parsed.text_fragments.append(f"dispense {reagent}")
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="dispense",
                    text=f"dispense {reagent} into {obj}".strip(),
                    params={"object": obj, "reagent": reagent, "dispenses": dispenses},
                )
            )

        elif op == "incubate":
            temp_raw = ins.get("temperature") or ins.get("where")
            dur_raw = ins.get("duration")
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="incubate",
                    text=f"incubate {ins.get('object', '')} at {temp_raw} for {dur_raw}",
                    params={
                        "object": str(ins.get("object") or ""),
                        "temperature_raw": temp_raw,
                        "temperature_c": _parse_temperature_c(temp_raw),
                        "duration_raw": dur_raw,
                        "duration_s": _parse_duration_s(dur_raw),
                    },
                )
            )

        elif op == "spin":
            acc_raw = ins.get("acceleration") or ins.get("speed")
            rpm, rcf_g = _parse_spin_speed(acc_raw)
            if rpm is None and ins.get("rpm") is not None:
                rpm = float(ins["rpm"])
            if rcf_g is None and ins.get("rcf") is not None:
                rcf_g = float(ins["rcf"])
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="spin",
                    text=f"spin {ins.get('object', '')} at {acc_raw or ''}",
                    params={
                        "object": str(ins.get("object") or ""),
                        "speed_raw": acc_raw,
                        "rpm": rpm,
                        "rcf_g": rcf_g,
                        "rotor_radius": ins.get("rotor_radius") or ins.get("rotor_radius_mm"),
                        "duration_raw": ins.get("duration"),
                        "duration_s": _parse_duration_s(ins.get("duration")),
                        "temperature_c": _parse_temperature_c(ins.get("temperature")),
                    },
                )
            )

        elif op == "thermocycle":
            tc_steps: list[dict[str, Any]] = []
            groups = ins.get("groups")
            if isinstance(groups, list):
                for g_idx, grp in enumerate(groups):
                    if not isinstance(grp, Mapping):
                        continue
                    for s_idx, st in enumerate(grp.get("steps") or ()):
                        if isinstance(st, Mapping):
                            tc_steps.append(
                                {
                                    "anchor": f"{anchor}.groups[{g_idx}].steps[{s_idx}]",
                                    "temperature_raw": st.get("temperature"),
                                    "temperature_c": _parse_temperature_c(st.get("temperature")),
                                    "duration_raw": st.get("duration"),
                                    "duration_s": _parse_duration_s(st.get("duration")),
                                }
                            )
            elif isinstance(ins.get("steps"), list):
                for s_idx, st in enumerate(ins["steps"]):
                    if isinstance(st, Mapping):
                        tc_steps.append(
                            {
                                "anchor": f"{anchor}.steps[{s_idx}]",
                                "temperature_raw": st.get("temperature"),
                                "temperature_c": _parse_temperature_c(st.get("temperature")),
                                "duration_raw": st.get("duration"),
                                "duration_s": _parse_duration_s(st.get("duration")),
                            }
                        )
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="thermocycle",
                    text=f"thermocycle {ins.get('object', '')} ({len(tc_steps)} steps)",
                    params={
                        "object": str(ins.get("object") or ""),
                        "volume_ul": _parse_volume_ul(ins.get("volume")),
                        "steps": tc_steps,
                    },
                )
            )

        else:
            desc = str(ins.get("description") or ins.get("name") or op)
            parsed.text_fragments.append(desc)
            parsed.steps.append(
                _ProtocolStep(step_id=step_id, anchor=anchor, op=op, text=desc, params=dict(ins))
            )

    return parsed


def _extract_labop_params(node: Mapping[str, Any]) -> dict[str, Any]:
    """Flatten LabOP/SBOL parameter/input lists or dicts into a lowercase-keyed dict."""
    out: dict[str, Any] = {}
    for field_name in ("parameters", "inputs", "input", "hasInput", "arguments"):
        raw = node.get(field_name)
        if isinstance(raw, Mapping):
            for k, v in raw.items():
                out[str(k).strip().lower()] = v
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                key = str(
                    item.get("name")
                    or item.get("parameter")
                    or item.get("sbol:displayId")
                    or item.get("id")
                    or item.get("@id")
                    or ""
                ).strip()
                if not key:
                    continue
                low_key = _local_ld_name(key).lower()
                if "value" in item:
                    if item.get("unit") or item.get("units"):
                        out[low_key] = {
                            "value": item["value"],
                            "unit": item.get("unit") or item.get("units"),
                        }
                    else:
                        out[low_key] = item["value"]
                elif "om:hasNumericalValue" in item:
                    out[low_key] = item
                else:
                    out[low_key] = dict(item)
                if item.get("container_type"):
                    out.setdefault("container_type", item["container_type"])
                if item.get("well"):
                    out.setdefault("well", item["well"])
    for direct_key in (
        "temperature",
        "duration",
        "time",
        "volume",
        "amount",
        "speed",
        "acceleration",
        "rpm",
        "rcf",
        "rotor_radius",
        "container",
        "container_type",
        "destination",
        "well",
        "reagent",
        "rrid",
    ):
        if direct_key in node and direct_key not in out:
            out[direct_key] = node[direct_key]
    return out


def _parse_labop(data: dict[str, Any]) -> _ParsedProtocol:
    parsed = _ParsedProtocol(protocol_format="labop", title="LabOP Protocol")

    nodes: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(data.get("@graph"), list):
        for idx, item in enumerate(data["@graph"]):
            if isinstance(item, Mapping):
                nodes.append((f"@graph[{idx}]", item))
    else:
        nodes.append(("root", data))

    for list_key in (
        "activities",
        "nodes",
        "steps",
        "actions",
        "primitives",
        "components",
        "materials",
    ):
        raw_list = data.get(list_key)
        if isinstance(raw_list, list):
            for idx, item in enumerate(raw_list):
                if isinstance(item, Mapping):
                    nodes.append((f"{list_key}[{idx}]", item))

    extra_nodes: list[tuple[str, Mapping[str, Any]]] = []
    for base_anchor, node in nodes:
        if base_anchor == "root":
            continue
        for sub_key in ("activities", "nodes", "steps", "actions", "parameters"):
            sub = node.get(sub_key)
            if isinstance(sub, list):
                for s_idx, item in enumerate(sub):
                    if isinstance(item, Mapping) and _local_ld_name(
                        item.get("@type") or item.get("type")
                    ) in (
                        "Activity",
                        "CallBehaviorAction",
                        "Primitive",
                        "ContainerSpec",
                        "Container",
                    ):
                        extra_nodes.append((f"{base_anchor}.{sub_key}[{s_idx}]", item))
    nodes.extend(extra_nodes)

    step_counter = 0
    for anchor, node in nodes:
        node_type = _local_ld_name(node.get("@type") or node.get("type"))
        node_name = str(
            node.get("name") or node.get("title") or node.get("sbol:displayId") or ""
        ).strip()
        node_desc = str(node.get("description") or node.get("sbol:description") or "").strip()

        if node_type == "Protocol":
            if node_name:
                parsed.title = node_name
            if node_desc:
                parsed.text_fragments.append(node_desc)
            for p_item in node.get("parameters") or ():
                if isinstance(p_item, Mapping):
                    p_name = str(p_item.get("name") or "")
                    p_val = p_item.get("value") or p_item.get("default") or ""
                    if p_name or p_val:
                        parsed.text_fragments.append(f"{p_name}: {p_val}".strip())
                    if p_item.get("container_type"):
                        c_type, cap = _resolve_container_capacity_ul(str(p_item["container_type"]))
                        c_name = p_name or c_type
                        parsed.containers[c_name] = _ContainerSpec(
                            name=c_name,
                            container_type=c_type,
                            max_well_volume_ul=cap,
                            anchor=f"{anchor}.parameters.{c_name}",
                        )
            continue

        if node_type in ("Container", "ContainerSpec", "EmptyContainer", "SampleArray"):
            c_name = node_name or str(node.get("@id") or node.get("id") or anchor)
            raw_ct = str(
                node.get("container_type")
                or node.get("spec")
                or node.get("queryString")
                or node_name
            )
            c_type, cap = _resolve_container_capacity_ul(raw_ct)
            parsed.containers[c_name] = _ContainerSpec(
                name=c_name,
                container_type=c_type or raw_ct,
                max_well_volume_ul=cap,
                anchor=anchor,
            )
            continue

        if node_type in ("Component", "Material", "Reagent"):
            r_name = node_name or str(node.get("@id") or "")
            if r_name:
                rrid = str(node["rrid"]).strip() if node.get("rrid") else None
                parsed.reagents.append(
                    _ReagentMention(
                        name=r_name,
                        kind=_classify_reagent_kind(
                            r_name, str(node.get("role") or node.get("kind") or "")
                        ),
                        rrid=rrid,
                        catalog=str(node["catalog"]) if node.get("catalog") else None,
                        vendor=str(node["vendor"]) if node.get("vendor") else None,
                        anchor=anchor,
                    )
                )
                parsed.text_fragments.append(f"{r_name} {node_desc} {rrid or ''}".strip())
            continue

        prim_raw = (
            node.get("primitive")
            or node.get("behavior")
            or node.get("op")
            or (node_name if node_type in ("Activity", "Primitive", "CallBehaviorAction") else "")
        )
        prim = _local_ld_name(prim_raw).lower()
        if not prim and node_type not in ("Activity", "Primitive", "CallBehaviorAction"):
            continue

        params = _extract_labop_params(node)
        step_id = f"labop_{step_counter}"
        step_counter += 1
        if node_desc:
            parsed.text_fragments.append(node_desc)
        if node_name:
            parsed.text_fragments.append(node_name)

        if any(k in prim for k in ("transfer", "pipette", "dispense", "provision", "aliquot")):
            vol_raw = params.get("amount") or params.get("volume")
            vol_ul = _parse_volume_ul(vol_raw)
            dest = params.get("destination") or params.get("container") or params.get("target")
            dest_name = ""
            dest_well = str(params.get("well") or "0")
            if isinstance(dest, Mapping):
                dest_name = str(
                    dest.get("name") or dest.get("container") or dest.get("id") or "dest"
                )
                dest_well = str(dest.get("well") or dest_well)
                if dest.get("container_type"):
                    c_type, cap = _resolve_container_capacity_ul(str(dest["container_type"]))
                    parsed.containers[dest_name] = _ContainerSpec(
                        name=dest_name,
                        container_type=c_type,
                        max_well_volume_ul=cap,
                        anchor=anchor,
                    )
            elif isinstance(dest, str):
                dest_name, dest_well = _split_well_ref(dest)
            if params.get("container_type") and dest_name not in parsed.containers:
                c_type, cap = _resolve_container_capacity_ul(str(params["container_type"]))
                c_key = dest_name or c_type
                parsed.containers[c_key] = _ContainerSpec(
                    name=c_key, container_type=c_type, max_well_volume_ul=cap, anchor=anchor
                )
                dest_name = c_key
            transfers = []
            if vol_ul is not None and dest_name:
                transfers.append(
                    {
                        "from": str(params.get("source") or ""),
                        "to": f"{dest_name}/{dest_well}",
                        "volume": vol_raw,
                        "volume_ul": vol_ul,
                        "anchor": anchor,
                    }
                )
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="pipette",
                    text=f"{prim} {vol_raw or ''} -> {dest_name}/{dest_well}",
                    params={"transfers": transfers},
                )
            )
        elif any(k in prim for k in ("incubat", "hold", "heat", "cool")):
            t_raw = params.get("temperature") or params.get("temp")
            d_raw = params.get("duration") or params.get("time")
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="incubate",
                    text=f"incubate temp={t_raw} duration={d_raw}",
                    params={
                        "temperature_raw": t_raw,
                        "temperature_c": _parse_temperature_c(t_raw),
                        "duration_raw": d_raw,
                        "duration_s": _parse_duration_s(d_raw),
                    },
                )
            )
        elif any(k in prim for k in ("spin", "centrifug")):
            spd_raw = params.get("acceleration") or params.get("speed")
            rpm, rcf_g = _parse_spin_speed(spd_raw)
            if rpm is None and params.get("rpm") is not None:
                rpm = float(params["rpm"])
            if rcf_g is None and params.get("rcf") is not None:
                rcf_g = float(params["rcf"])
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="spin",
                    text=f"spin speed={spd_raw or rpm or rcf_g}",
                    params={
                        "speed_raw": spd_raw,
                        "rpm": rpm,
                        "rcf_g": rcf_g,
                        "rotor_radius": params.get("rotor_radius"),
                        "duration_raw": params.get("duration") or params.get("time"),
                        "duration_s": _parse_duration_s(
                            params.get("duration") or params.get("time")
                        ),
                        "temperature_c": _parse_temperature_c(params.get("temperature")),
                    },
                )
            )
        elif any(k in prim for k in ("thermocycle", "pcr")):
            raw_steps = node.get("steps") or params.get("steps") or []
            tc_steps: list[dict[str, Any]] = []
            if isinstance(raw_steps, list):
                for s_idx, st in enumerate(raw_steps):
                    if isinstance(st, Mapping):
                        t_raw = st.get("temperature")
                        d_raw = st.get("duration") or st.get("time")
                        tc_steps.append(
                            {
                                "anchor": f"{anchor}.steps[{s_idx}]",
                                "temperature_raw": t_raw,
                                "temperature_c": _parse_temperature_c(t_raw),
                                "duration_raw": d_raw,
                                "duration_s": _parse_duration_s(d_raw),
                            }
                        )
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op="thermocycle",
                    text=f"thermocycle ({len(tc_steps)} steps)",
                    params={"steps": tc_steps},
                )
            )
        else:
            parsed.steps.append(
                _ProtocolStep(
                    step_id=step_id,
                    anchor=anchor,
                    op=prim or "activity",
                    text=node_desc or node_name or prim,
                    params=params,
                )
            )

    return parsed


def _parse_protocols_io(data: dict[str, Any]) -> _ParsedProtocol:
    root = data["protocol"] if isinstance(data.get("protocol"), Mapping) else data
    title = str(root.get("title") or root.get("protocol_name") or "Protocols.io Protocol")
    parsed = _ParsedProtocol(protocol_format="protocols_io", title=title)

    for text_key in ("title", "description", "abstract", "guidelines", "before_start", "warnings"):
        val = root.get(text_key)
        if isinstance(val, str) and val.strip():
            parsed.text_fragments.append(_strip_html(val))

    for list_key in ("materials", "reagents"):
        items = root.get(list_key)
        if not isinstance(items, list):
            continue
        for idx, mat in enumerate(items):
            if not isinstance(mat, Mapping):
                continue
            name = str(mat.get("name") or mat.get("title") or "").strip()
            if not name:
                continue
            rrid = str(mat["rrid"]).strip() if mat.get("rrid") else None
            if rrid is None:
                m_rrid = RRID_TOKEN_RE.search(
                    f"{name} {mat.get('url') or ''} {mat.get('notes') or ''}"
                )
                if m_rrid is not None:
                    rrid = f"RRID:{m_rrid.group(1)}"
            catalog = (
                str(mat.get("catalog_number") or mat.get("catalog") or mat.get("sku") or "").strip()
                or None
            )
            vendor = str(mat.get("vendor") or mat.get("company") or "").strip() or None
            kind = _classify_reagent_kind(name, str(mat.get("type") or mat.get("kind") or ""))
            anchor = f"{list_key}[{idx}]"
            parsed.reagents.append(
                _ReagentMention(
                    name=name,
                    kind=kind,
                    rrid=rrid,
                    catalog=catalog,
                    vendor=vendor,
                    anchor=anchor,
                )
            )
            frag_parts = [name]
            if vendor:
                frag_parts.append(vendor)
            if catalog:
                frag_parts.append(f"Cat# {catalog}")
            if rrid:
                frag_parts.append(rrid)
            parsed.text_fragments.append(" ".join(frag_parts))

            if (
                mat.get("mass")
                and (mat.get("molarity") or mat.get("concentration"))
                and mat.get("volume")
            ):
                parsed.extracted_recipes.append(
                    {
                        "id": f"{anchor}:{name}",
                        "reagent": name,
                        "mass": mat["mass"],
                        "molarity": mat.get("molarity") or mat.get("concentration"),
                        "volume": mat["volume"],
                        "mw_g_per_mol": mat.get("mw_g_per_mol"),
                        "anchor": anchor,
                    }
                )

    steps = root.get("steps")
    if isinstance(steps, list):
        for idx, st in enumerate(steps):
            if not isinstance(st, Mapping):
                continue
            anchor = f"steps[{idx}]"
            step_title = _strip_html(str(st.get("title") or ""))
            step_body = _strip_html(
                str(st.get("description") or st.get("step") or st.get("body") or "")
            )
            combined_text = f"{step_title}. {step_body}".strip(". ") if step_title else step_body
            if combined_text:
                parsed.text_fragments.append(combined_text)

            comps = st.get("components")
            step_params: dict[str, Any] = {"prose_text": combined_text}
            if isinstance(comps, list):
                transfers: list[dict[str, Any]] = []
                for c_idx, comp in enumerate(comps):
                    if not isinstance(comp, Mapping):
                        continue
                    ctype = str(comp.get("type") or comp.get("name") or "").strip().lower()
                    if ctype in ("temperature", "temp"):
                        raw_t = _coerce_quantity_str(comp)
                        step_params["temperature_raw"] = raw_t
                        step_params["temperature_c"] = _parse_temperature_c(raw_t)
                    elif ctype in ("duration", "time"):
                        raw_d = _coerce_quantity_str(comp)
                        step_params["duration_raw"] = raw_d
                        step_params["duration_s"] = _parse_duration_s(raw_d)
                    elif ctype in ("amount", "volume"):
                        raw_v = _coerce_quantity_str(comp)
                        vol_ul = _parse_volume_ul(raw_v)
                        cont = str(comp.get("container") or comp.get("container_type") or "")
                        if cont and vol_ul is not None:
                            canon_ct, cap = _resolve_container_capacity_ul(cont)
                            parsed.containers.setdefault(
                                cont,
                                _ContainerSpec(
                                    name=cont,
                                    container_type=canon_ct or cont,
                                    max_well_volume_ul=cap,
                                    anchor=f"{anchor}.components[{c_idx}]",
                                ),
                            )
                            transfers.append(
                                {
                                    "from": "",
                                    "to": f"{cont}/{comp.get('well', '0')}",
                                    "volume": raw_v,
                                    "volume_ul": vol_ul,
                                    "anchor": f"{anchor}.components[{c_idx}]",
                                }
                            )
                    elif ctype in ("centrifuge", "spin", "speed"):
                        raw_s = _coerce_quantity_str(comp)
                        rpm, rcf_g = _parse_spin_speed(raw_s)
                        step_params["rpm"] = rpm
                        step_params["rcf_g"] = rcf_g
                        step_params["rotor_radius"] = comp.get("rotor_radius")
                if transfers:
                    step_params["transfers"] = transfers

            parsed.steps.append(
                _ProtocolStep(
                    step_id=f"pio_{st.get('id', idx)}",
                    anchor=anchor,
                    op="protocols_io_step",
                    text=combined_text,
                    params=step_params,
                )
            )

    return parsed


def _parse_prose(payload: str | dict[str, Any] | ParsedDoc) -> _ParsedProtocol:
    parsed = _ParsedProtocol(protocol_format="prose", title="Methods Prose")

    doc_obj: ParsedDoc | None = None
    segments: list[tuple[str, str]] = []

    if isinstance(payload, ParsedDoc):
        doc_obj = payload
    elif isinstance(payload, dict) and isinstance(payload.get("text_blocks"), list):
        doc_obj = ParsedDoc.from_dict(payload)

    if doc_obj is not None:
        parsed.parsed_doc = doc_obj
        parsed.title = str((doc_obj.metadata or {}).get("title") or "Methods Prose")
        for b_idx, blk in enumerate(doc_obj.text_blocks):
            if blk.text and blk.text.strip():
                segments.append((f"page:{blk.page}:block:{b_idx}", blk.text))
    elif isinstance(payload, dict):
        segments.append(("prose:json", json.dumps(payload, ensure_ascii=False)))
    else:
        segments.append(("prose", str(payload)))

    step_idx = 0
    for seg_anchor, seg_text in segments:
        parsed.text_fragments.append(seg_text)
        for s_idx, sentence in enumerate(_SENTENCE_SPLIT_RE.split(seg_text)):
            cleaned = sentence.strip()
            if not cleaned:
                continue
            parsed.steps.append(
                _ProtocolStep(
                    step_id=f"prose_{step_idx}",
                    anchor=f"{seg_anchor}:S{s_idx + 1}",
                    op="prose_sentence",
                    text=cleaned,
                    params={"prose_text": cleaned},
                )
            )
            step_idx += 1

    return parsed
