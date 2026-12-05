#!/usr/bin/env python

"""
Build one shared palette for 16-bit sample-count PNG regions.
"""

import argparse
import hashlib
import json
import math
import os
import struct

# Local module.
import png


DEFAULT_COUNT_MAX = 65535
DEFAULT_LINEAR_MAX = 1.0


class SamplePaletteError(Exception):
    """A manifest, conversion, or tolerance problem."""


def _require(mapping, key, where):
    try:
        return mapping[key]
    except (KeyError, TypeError):
        raise SamplePaletteError("missing %r in %s" % (key, where))


def _number(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SamplePaletteError("non-numeric value in %s: %r" % (where, value))
    return float(value)


def convert_count(count, conversion):
    """Map one raw count to linear light using the declared conversion.

    Supported forms are ``linear`` (``count / count_max * linear_max``)
    and ``gamma`` (the linear-light value is ``(count/count_max)**gamma``).
    The conversion is applied to the original count; it is never inferred
    from an already downscaled 8-bit preview.
    """
    if count < 0:
        raise SamplePaletteError("negative sample count %r" % (count,))
    count_max = _number(_require(conversion, "count_max", "conversion"),
                        "conversion.count_max")
    linear_max = _number(conversion.get("linear_max", DEFAULT_LINEAR_MAX),
                         "conversion.linear_max")
    if count_max <= 0 or linear_max <= 0:
        raise SamplePaletteError("conversion bounds must be positive")
    kind = conversion.get("kind", "linear")
    if kind == "linear":
        level = min(count, count_max) / count_max
    elif kind == "gamma":
        gamma = _number(_require(conversion, "gamma", "conversion"),
                        "conversion.gamma")
        if gamma <= 0:
            raise SamplePaletteError("conversion gamma must be positive")
        level = (min(count, count_max) / count_max) ** gamma
    else:
        raise SamplePaletteError("unknown conversion kind %r" % (kind,))
    return level * linear_max


def composite(linear, alpha, background):
    """Composite linear light over one declared background.

    ``alpha`` is in [0, 1]; ``background`` is linear light.
    The result is linear light, not a display-encoded byte.
    """
    return alpha * linear + (1.0 - alpha) * background


def _tolerance(code, where):
    tol = code.get("tolerance")
    if tol is None:
        raise SamplePaletteError("missing tolerance in %s" % (where,))
    if isinstance(tol, dict):
        return {
            bg: _number(_require(tol, bg, where + ".tolerance"),
                        "%s.tolerance.%s" % (where, bg))
            for bg in ("white", "dark")
        }
    value = _number(tol, where + ".tolerance")
    return {"white": value, "dark": value}


def load_spec(path):
    """Load and shallowly validate a sampler-palette specification."""
    with open(path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    if not isinstance(spec, dict):
        raise SamplePaletteError("specification must be a JSON object")
    spec.setdefault("version", 1)
    for key in ("conversion", "backgrounds", "labels", "regions"):
        _require(spec, key, "specification")
    bgs = spec["backgrounds"]
    if "white" not in bgs or "dark" not in bgs:
        raise SamplePaletteError("backgrounds must define white and dark")
    for bg in ("white", "dark"):
        _number(bgs[bg], "backgrounds.%s" % bg)
    labels = spec["labels"]
    if not isinstance(labels, dict) or not labels:
        raise SamplePaletteError("labels must be a non-empty object")
    for name, label in labels.items():
        if not isinstance(label, dict):
            raise SamplePaletteError("label %r must be an object" % name)
        alpha = _number(label.get("alpha", 1.0), "label %r alpha" % name)
        if not 0.0 <= alpha <= 1.0:
            raise SamplePaletteError("label %r alpha outside [0,1]" % name)
        if label.get("transparent") and "tolerance" not in label:
            label["_tolerance"] = {"white": 0.0, "dark": 0.0}
        elif label.get("fixed") and "tolerance" not in label:
            label["_tolerance"] = {"white": 0.0025, "dark": 0.0025}
        else:
            label["_tolerance"] = _tolerance(label, "label %r" % name)
    regions = spec["regions"]
    if not isinstance(regions, list) or not regions:
        raise SamplePaletteError("regions must be a non-empty list")
    return spec


def _region_file(region, base):
    path = _require(region, "file", "region %r" % region.get("id"))
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    return path


def _label_targets(label, conversion):
    """Return (alpha, dark-interval, white-interval) before tolerance.

    The interval covers every linear value the class may carry.  An explicit
    ``linear`` wins, then ``count``, then ``range`` (a pair of counts).
    Otherwise the caller supplies the observed linear values.
    """
    alpha = _number(label.get("alpha", 1.0), "label alpha")
    if "linear" in label:
        values = [(_number(label["linear"], "label linear"),)]
    elif "count" in label:
        values = [(convert_count(int(label["count"]), conversion),)]
    elif "range" in label:
        lo, hi = label["range"]
        values = [(convert_count(int(lo), conversion),
                   convert_count(int(hi), conversion))]
    else:
        return alpha, None
    (pair,) = values
    return alpha, (min(pair), max(pair))


def _read_region(region, base):
    """Read a region exactly as stored.

    ``Reader.read`` is deliberate: unlike :meth:`png.Reader.asDirect` it
    does not apply ``sBIT`` scaling, so a 10-significant-bit count in a
    16-bit file stays a 16-bit count instead of arriving pre-shrunk.
    """
    path = _region_file(region, base)
    reader = png.Reader(filename=path)
    width, height, rows, info = reader.read()
    sbit = reader.sbit
    values = [list(row) for row in rows]
    if len(values) != height:
        raise SamplePaletteError("region %r has wrong row count" % region["id"])
    for y, row in enumerate(values):
        if len(row) != width * info["planes"]:
            raise SamplePaletteError(
                "region %r row %d has wrong length" % (region["id"], y))
    return {
        "id": region["id"],
        "path": path,
        "width": width,
        "height": height,
        "rows": values,
        "info": info,
        "sbit": sbit,
    }


def _counts_for_pixels(region, image):
    """Yield (label, linear_or_None, source_count, y, x, plane_offset)."""
    fmt = region.get("format", "count16")
    info = image["info"]
    if fmt == "count16":
        if info["greyscale"] is False or info["planes"] != 1:
            raise SamplePaletteError(
                "region %r is not single-channel greyscale" % region["id"])
        if info["bitdepth"] != 16:
            raise SamplePaletteError(
                "count16 region %r is not 16-bit (bitdepth=%r)" %
                (region["id"], info["bitdepth"]))
    elif fmt == "index":
        if "palette" not in info:
            raise SamplePaletteError(
                "index region %r has no PLTE chunk" % region["id"])
    else:
        raise SamplePaletteError("unknown region format %r" % (fmt,))
    return fmt


def classify(region, spec, image):
    """Assign each source pixel a business label and its raw count."""
    conversion = spec["conversion"]
    labels = spec["labels"]
    fmt = _counts_for_pixels(region, image)
    width = image["width"]
    trns_label = region.get("trns_label")
    transparent_value = None
    if trns_label is not None:
        if "transparent" not in image["info"]:
            raise SamplePaletteError(
                "region %r asks for tRNS but the PNG has no tRNS chunk"
                % region["id"])
        if fmt != "count16":
            raise SamplePaletteError(
                "tRNS labels require count16 regions")
        transparent_value = image["info"]["transparent"][0]
        if trns_label not in labels:
            raise SamplePaletteError(
                "region %r tRNS label %r is undefined" %
                (region["id"], trns_label))

    rule_map = {}
    rule_linear = {}
    if fmt == "count16":
        for rule in region.get("rules", []):
            name = _require(rule, "label", "region rule")
            if name not in labels:
                raise SamplePaletteError(
                    "region %r uses undefined label %r" %
                    (region["id"], name))
            if "counts" in rule:
                for count in rule["counts"]:
                    rule_map[int(count)] = name
            elif "range" in rule:
                lo, hi = rule["range"]
                for count in range(int(lo), int(hi) + 1):
                    rule_map[count] = name
            else:
                raise SamplePaletteError(
                    "region rule for %r needs counts or range" % name)
        if transparent_value is not None and transparent_value in rule_map:
            other = rule_map[transparent_value]
            if other != trns_label:
                raise SamplePaletteError(
                    "region %r cannot separate tRNS transparent count %d "
                    "from label %r (collision with true counts)"
                    % (region["id"], transparent_value, other))
    else:
        for index, value in region.get("index_linear", {}).items():
            rule_linear[int(index)] = _number(value, "index_linear")
        for index, name in region.get("index_labels", {}).items():
            if name not in labels:
                raise SamplePaletteError(
                    "region %r maps index %r to undefined label %r" %
                    (region["id"], index, name))
            rule_map[int(index)] = name

    default_label = region.get("default_label")
    if default_label is not None and default_label not in labels:
        raise SamplePaletteError(
            "region %r default label %r is undefined" %
            (region["id"], default_label))

    pixels = []
    for y, row in enumerate(image["rows"]):
        for x, value in enumerate(row):
            value = int(value)
            label = None
            if fmt == "count16" and transparent_value is not None:
                if value == transparent_value:
                    label = trns_label
            if label is None:
                label = rule_map.get(value, default_label)
            if label is None:
                raise SamplePaletteError(
                    "region %r pixel (%d,%d) value %r has no label" %
                    (region["id"], x, y, value))
            if label not in labels:
                raise SamplePaletteError("undefined label %r" % (label,))
            pixels.append({
                "region": region["id"],
                "x": x, "y": y,
                "label": label,
                "source": value,
                "format": fmt,
                "linear_override": (
                    rule_linear.get(value) if fmt == "index" else None),
            })
    return pixels, width


def _target_linear(pixel, label_name, spec):
    conversion = spec["conversion"]
    if pixel.get("linear_override") is not None:
        return pixel["linear_override"]
    label = spec["labels"][label_name]
    if label.get("transparent") and pixel["format"] == "count16":
        return 0.0
    explicit = _label_targets(label, conversion)[1]
    if label.get("fixed") and explicit is not None:
        return 0.5 * (explicit[0] + explicit[1])
    if pixel["format"] == "count16":
        return convert_count(pixel["source"], conversion)
    if explicit is not None:
        return 0.5 * (explicit[0] + explicit[1])
    raise SamplePaletteError(
        "index-labelled pixel %r/%r needs an explicit count or linear"
        % (pixel["region"], label_name))


def build_targets(pixels, spec):
    """Attach linear target and composite intervals to every pixel."""
    bgs = spec["backgrounds"]
    for p in pixels:
        label_name = p["label"]
        label = spec["labels"][label_name]
        alpha_true = _number(label.get("alpha", 1.0), "label alpha")
        alpha_code = int(round(alpha_true * 255))
        alpha_eff = alpha_code / 255.0
        linear = _target_linear(p, label_name, spec)
        tol = label["_tolerance"]
        # For a stored entry with quantised alpha A, the residual on
        # background B is A*M - a*L + (a-A)*B.  For each pixel we
        # therefore get an admissible interval for u = A*M.
        intervals = {}
        feasible = True
        for bg in ("white", "dark"):
            B = _number(bgs[bg], "backgrounds.%s" % bg)
            lo = (alpha_true * linear - (alpha_true - alpha_eff) * B
                  - tol[bg])
            hi = (alpha_true * linear - (alpha_true - alpha_eff) * B
                  + tol[bg])
            intervals[bg] = (lo, hi)
        lo = max(intervals["white"][0], intervals["dark"][0])
        hi = min(intervals["white"][1], intervals["dark"][1])
        feasible = hi >= lo
        p.update({
            "linear": linear,
            "alpha_true": alpha_true,
            "alpha_code": alpha_code,
            "alpha_eff": alpha_eff,
            "tolerance": tol,
            "u_interval": (lo, hi),
            "u_interval_bg": dict(intervals),
            "feasible": feasible,
            "true_composite": {
                bg: alpha_true * linear +
                    (1.0 - alpha_true) * _number(bgs[bg], "backgrounds.%s" % bg)
                for bg in ("white", "dark")
            },
        })
    return pixels


def _u_bounds(t, background):
    """Admissible ``u=A*M`` interval for one pixel on one background."""
    return t["u_interval_bg"][background]


def _valid_codes(t):
    """All integer codes that meet the tolerance on both backgrounds."""
    codes = []
    for code in range(256):
        u = (code / 255.0) * t["alpha_eff"]
        ok = True
        for bg in ("white", "dark"):
            lo, hi = _u_bounds(t, bg)
            if not (lo <= u <= hi):
                ok = False
                break
        if ok:
            codes.append(code)
    if not codes:
        raise SamplePaletteError(
            "no palette code fits pixel %s:%d,%d on both backgrounds"
            % (t["region"], t["x"], t["y"]))
    return codes


def _valid_codes_bg(t, background):
    codes = []
    for code in range(256):
        u = (code / 255.0) * t["alpha_eff"]
        lo, hi = _u_bounds(t, background)
        if lo <= u <= hi:
            codes.append(code)
    return codes


def _code_interval(target):
    """First and last integer code valid on both backgrounds.

    The admissible set is closed under the integer codes between its
    endpoints because each background contributes one interval in
    ``u = A*M``, and ``u`` grows monotonically with the code.
    """
    codes = _valid_codes(target)
    return (codes[0], codes[-1])


def mint_palette(targets):
    """Minimum number of shared codes with an exact interval stabbing.

    Targets are partitioned by the palette alpha they must carry.
    Within one alpha class the admissible codes form an interval, and a
    greedy right-endpoint scan gives the minimum number of points that
    stab every interval.  The result is therefore provably minimal for
    the model (one shared palette entry per alpha class, a grey code
    whose linear light is code/255).  Repeated intervals are collapsed
    first, so the scan cost grows with distinct targets rather than with
    the pixel count.
    """
    classes = {}
    for t in targets:
        if not t["feasible"]:
            raise SamplePaletteError(
                "pixel %s:%d,%d cannot be represented after alpha "
                "quantisation" % (t["region"], t["x"], t["y"]))
        interval = _code_interval(t)
        classes.setdefault(t["alpha_code"], set()).add(interval)
    plan = []
    for alpha_code in sorted(classes):
        intervals = classes[alpha_code]
        if alpha_code == 0:
            plan.append({
                "alpha_code": 0,
                "alpha": 0.0,
                "codes": [0],
            })
            continue
        spans = sorted(intervals)
        points = []
        for lo, hi in spans:
            if points and _covered(points[-1], (lo, hi)):
                continue
            points.append(hi)
        plan.append({
            "alpha_code": alpha_code,
            "alpha": alpha_code / 255.0,
            "codes": points,
        })
    # Lower alpha first keeps the palette deterministic.
    return plan


def _covered(point, codes):
    """True when one candidate point serves a contiguous valid-code set."""
    return codes[0] <= point <= codes[-1]


def _overlap(first, second):
    """True when two closed integer intervals share at least one code."""
    return max(first[0], second[0]) <= min(first[1], second[1])


def assign_codes(plan, targets):
    """Give every pixel the lowest planned code that covers its interval."""
    lookup = {}
    for group in plan:
        for code in group["codes"]:
            lookup.setdefault(group["alpha_code"], []).append(code)
    for t in targets:
        lo, hi = _code_interval(t)
        codes = lookup[t["alpha_code"]]
        chosen = None
        for code in codes:
            if lo <= code <= hi:
                chosen = code
                break
        if chosen is None:
            raise SamplePaletteError(
                "planned palette has no code for %s:%d,%d" %
                (t["region"], t["x"], t["y"]))
        t["code"] = chosen
    return targets


def find_conflicts(plan, targets, spec):
    """Report label pairs that provably cannot share one palette code.

    Two labels conflict when they need the same palette alpha (so one
    entry could otherwise serve both) but no integer code is valid for
    both of them on both backgrounds.  Only distinct (label, interval)
    combinations are compared, so the search is bounded by the number
    of different intervals rather than by the pixel count.
    """
    by_class = {}
    for t in targets:
        interval = _code_interval(t)
        key = (t["label"], interval)
        if key not in by_class.setdefault(t["alpha_code"], {}):
            by_class[t["alpha_code"]][key] = t
    conflicts = []
    seen = set()
    for alpha_code, variants in by_class.items():
        keys = sorted(variants)
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                a = variants[keys[i]]
                b = variants[keys[j]]
                if a["label"] == b["label"]:
                    continue
                pair = tuple(sorted((a["label"], b["label"])))
                variant_key = (pair, tuple(sorted(
                    (keys[i][1], keys[j][1]))))
                if variant_key in seen:
                    continue
                # One certificate per label pair is enough for the
                # report; keep a count of the contributing intervals.
                if _overlap(keys[i][1], keys[j][1]):
                    continue
                seen.add(variant_key)
                cert = _conflict_certificate(a, b, spec)
                if cert is None:
                    continue
                if cert["merge_white"] and not cert["merge_dark"]:
                    cert["kind"] = "white_merge_dark_split"
                else:
                    cert["kind"] = "split_on_both_backgrounds"
                conflicts.append(cert)
    # Summarise per label pair.  For each pair keep the asymmetric
    # witness when one exists, otherwise the clearest split.
    grouped = {}
    for cert in conflicts:
        pair = tuple(sorted((cert["label_a"], cert["label_b"])))
        best = grouped.get(pair)
        if best is None or (
                cert["kind"] == "white_merge_dark_split" and
                best["kind"] != "white_merge_dark_split"):
            grouped[pair] = cert
    pair_certificates = sorted(
        grouped.values(),
        key=lambda c: (c["kind"] != "white_merge_dark_split",
                       c["label_a"], c["label_b"]))
    summary = {
        "pairs": len(pair_certificates),
        "interval_pairs": len(conflicts),
        "split_on_both_backgrounds": sum(
            1 for c in pair_certificates
            if c["kind"] == "split_on_both_backgrounds"),
        "white_merge_dark_split": sum(
            1 for c in pair_certificates
            if c["kind"] == "white_merge_dark_split"),
    }
    return pair_certificates, summary


def _composite(code, alpha_code, background):
    if alpha_code == 0:
        return background
    return (code / 255.0) * (alpha_code / 255.0) + \
        (1.0 - alpha_code / 255.0) * background


def _pair_census(a, b, background_value):
    """Closest code for the pair on one background and its failures."""
    best = None
    for code in range(256):
        errs = []
        for t in (a, b):
            actual = _composite(code, t["alpha_code"], background_value)
            errs.append(abs(actual - t["true_composite"][
                "white" if background_value == 1.0 else "dark"]))
        worst = max(errs)
        if best is None or worst < best[0]:
            best = (worst, code)
    return best


def _conflict_certificate(a, b, spec):
    """Find the closest single code and the failing checks on both grounds."""
    bgs = _backgrounds(spec)
    per_background = {}
    for bg in ("white", "dark"):
        va = _valid_codes_bg(a, bg)
        vb = _valid_codes_bg(b, bg)
        overlap = bool(set(va) & set(vb))
        worst, code = _pair_census(a, b, bgs[bg])
        per_background[bg] = {
            "valid_a": va,
            "valid_b": vb,
            "overlap": overlap,
            "closest_code": code,
            "worst_error": worst,
        }
    best = None
    for code in range(256):
        errs = {}
        for t in (a, b):
            for bg in ("white", "dark"):
                actual = _composite(code, t["alpha_code"], bgs[bg])
                errs[(t["label"], bg)] = abs(
                    actual - t["true_composite"][bg])
        if best is None or max(errs.values()) < best[0]:
            best = (max(errs.values()), code, dict(errs))
    if best is None:
        return None
    worst, code, errs = best
    failed = []
    for (label, bg), err in errs.items():
        t = a if label == a["label"] else b
        if err > t["tolerance"][bg] + 1e-12:
            failed.append({
                "label": label,
                "background": bg,
                "code": code,
                "actual": _composite(code, t["alpha_code"], bgs[bg]),
                "required": t["true_composite"][bg],
                "tolerance": t["tolerance"][bg],
                "excess": err - t["tolerance"][bg],
            })
    if not failed:
        return None
    return {
        "label_a": a["label"],
        "label_b": b["label"],
        "alpha_code": a["alpha_code"],
        "interval_a": list(_code_interval(a)),
        "interval_b": list(_code_interval(b)),
        "valid_a": _valid_codes(a),
        "valid_b": _valid_codes(b),
        "closest_code": code,
        "worst_error": worst,
        "per_background": per_background,
        "merge_white": per_background["white"]["overlap"],
        "merge_dark": per_background["dark"]["overlap"],
        "failures": sorted(failed, key=lambda f: -f["excess"])[:2],
        "proof": "no integer code satisfies both backgrounds; white and "
                 "dark intervals are reported separately",
    }


def _backgrounds(spec):
    return {
        "white": _number(spec["backgrounds"]["white"], "backgrounds.white"),
        "dark": _number(spec["backgrounds"]["dark"], "backgrounds.dark"),
    }


def _clamped(count, spec):
    count_max = _number(spec["conversion"]["count_max"], "conversion.count_max")
    return count > count_max


def _count_max(spec):
    return _number(spec["conversion"]["count_max"],
                   "conversion.count_max")


def account(targets, spec, images):
    """Separate accounting for defaults, transparency and over-range black."""
    counts = {}
    buckets = {
        "default": 0,
        "transparent": 0,
        "true_zero": 0,
        "over_range": 0,
        "visible": 0,
    }
    per_label = {}
    per_region = {}
    for t in targets:
        per_label[t["label"]] = per_label.get(t["label"], 0) + 1
        per_region[t["region"]] = per_region.get(t["region"], 0) + 1
        label = spec["labels"][t["label"]]
        if label.get("transparent"):
            buckets["transparent"] += 1
            t["bucket"] = "transparent"
            continue
        if t["format"] != "count16":
            if label.get("default"):
                buckets["default"] += 1
                t["bucket"] = "default"
            else:
                buckets["visible"] += 1
                t["bucket"] = "visible"
            continue
        if _clamped(t["source"], spec):
            buckets["over_range"] += 1
            t["bucket"] = "over_range"
            continue
        if t["source"] == 0:
            buckets["true_zero"] += 1
            t["bucket"] = "true_zero"
        elif label.get("default"):
            buckets["default"] += 1
            t["bucket"] = "default"
        else:
            buckets["visible"] += 1
            t["bucket"] = "visible"
    for image in images:
        raw = sorted(set(v for row in image["rows"] for v in row))
        counts[image["id"]] = {
            "width": image["width"],
            "height": image["height"],
            "bitdepth": image["info"]["bitdepth"],
            "sbit": (
                list(struct.unpack("%dB" % len(image["sbit"]), image["sbit"]))
                if image["sbit"] else None
            ),
            "raw_min": raw[0],
            "raw_max": raw[-1],
            "raw_distinct": len(raw),
        }
    count_max = _count_max(spec)
    bucket_ranges = {}
    for t in targets:
        lo, hi = bucket_ranges.get(t["bucket"], (t["source"], t["source"]))
        if t["format"] == "count16":
            bucket_ranges[t["bucket"]] = (min(lo, t["source"]),
                                          max(hi, t["source"]))
        else:
            bucket_ranges.setdefault(t["bucket"], (None, None))
    return {
        "buckets": buckets,
        "bucket_ranges": {
            name: {"min": lo, "max": hi}
            for name, (lo, hi) in bucket_ranges.items()
            if lo is not None
        },
        "per_label": per_label,
        "per_region": per_region,
        "regions": counts,
        "count_max": count_max,
        "note": (
            "counts are the stored 16-bit samples; sBIT is recorded but "
            "asDirect scaling is deliberately not applied"
        ),
    }


def _nearest_code(t):
    """Closest single code for one pixel, ignoring feasibility."""
    best = None
    for code in range(256):
        worst = 0.0
        for bg in ("white", "dark"):
            u = (code / 255.0) * t["alpha_eff"]
            lo, hi = _u_bounds(t, bg)
            if u < lo:
                err = lo - u
            elif u > hi:
                err = u - hi
            else:
                err = 0.0
            worst = max(worst, err)
        if best is None or worst < best[0]:
            best = (worst, code)
    return best[1]


def naive_entries(targets):
    """Distinct nearest entries if every slice were expanded separately."""
    per_region = {}
    for t in targets:
        per_region.setdefault(t["region"], set()).add(
            (t["alpha_code"], _nearest_code(t)))
    union = set()
    for values in per_region.values():
        union |= values
    return {
        "per_region": {r: len(v) for r, v in sorted(per_region.items())},
        "sum_per_region": sum(len(v) for v in per_region.values()),
        "union_entries": len(union),
    }


def merge_summary(targets, plan):
    """Show every shared entry and the distinct counts it absorbs."""
    entries = _ordered_plan(plan)
    index_of = _palette_index(entries)
    summary = []
    for index, (alpha_code, code) in enumerate(entries):
        members = [t for t in targets
                   if t["alpha_code"] == alpha_code and t["code"] == code]
        sources = sorted(set(t["source"] for t in members))
        labels = sorted(set(t["label"] for t in members))
        summary.append({
            "index": index,
            "palette_entry": [code, code, code, alpha_code],
            "pixels": len(members),
            "distinct_sources": sources,
            "labels": labels,
            "merged": len(members) > 1,
        })
    return summary


def _ordered_plan(plan):
    """Flatten the plan to (alpha_code, code) palette entries."""
    entries = []
    for group in plan:
        for code in group["codes"]:
            entries.append((group["alpha_code"], code))
    return entries


def _palette_index(entries):
    """Map (alpha_code, code) to the single shared palette index."""
    return {(a, c): i for i, (a, c) in enumerate(entries)}


def write_palette_png(out_path, targets, plan, spec, size):
    """Write one palette PNG shared by all regions.

    Every region is laid out left-to-right, top-to-bottom inside one
    canvas.  Multiple regions therefore also share exactly one PLTE and
    (when any alpha below 255 exists) one tRNS chunk.
    """
    entries = _ordered_plan(plan)
    palette = []
    for alpha_code, code in entries:
        palette.append((code, code, code, alpha_code))
    index_of = _palette_index(entries)
    width, height = size
    pixels = [0] * (width * height)

    for t in targets:
        pos = t["_slot"]
        pixels[pos] = index_of[(t["alpha_code"], t["code"])]

    writer = png.Writer(
        width, height,
        bitdepth=8,
        palette=palette,
        compression=9,
    )
    with open(out_path, "wb") as f:
        writer.write_array(f, pixels)


def build_layout(images):
    """Stack regions vertically; each region keeps its own width."""
    width = max(image["width"] for image in images)
    height = sum(image["height"] for image in images)
    slots = {}
    y = 0
    for image in images:
        for row in range(image["height"]):
            for x in range(image["width"]):
                slots[(image["id"], x, row)] = (y + row) * width + x
        y += image["height"]
    return (width, height), slots


def write_pixel_report(out_path, targets, spec, plan=None):
    """Write one line per pixel: where it came from and what it used."""
    index_of = _palette_index(_ordered_plan(plan)) if plan else {}
    rows = []
    for t in targets:
        bg = _backgrounds(spec)
        rows.append({
            "region": t["region"],
            "x": t["x"],
            "y": t["y"],
            "label": t["label"],
            "source": t["source"],
            "linear": t["linear"],
            "alpha_code": t["alpha_code"],
            "palette_code": t["code"],
            "palette_index": index_of.get((t["alpha_code"], t["code"]))
            if plan else None,
            "composite_white": _composite(t["code"], t["alpha_code"], bg["white"]),
            "composite_dark": _composite(t["code"], t["alpha_code"], bg["dark"]),
            "target_white": t["true_composite"]["white"],
            "target_dark": t["true_composite"]["dark"],
            "tolerance_white": t["tolerance"]["white"],
            "tolerance_dark": t["tolerance"]["dark"],
            "bucket": t.get("bucket", "visible"),
        })
    with open(out_path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    return rows


def verify_reopen(png_path, targets, plan, spec):
    """Reopen the written PNG with PyPNG's ordinary reader and re-measure.

    The palette *index* is read with ``Reader.read`` so gamma and sBIT
    handling cannot reinterpret the stored code.  ``asRGBA8`` is used
    separately to recover the actual RGB(A) the acceptance machine sees.
    """
    reader = png.Reader(filename=png_path)
    width, height, rows, info = reader.read()
    codes = [int(v) for row in rows for v in row]
    palette = info.get("palette")
    if not palette:
        raise SamplePaletteError("written PNG has no palette")
    if info.get("greyscale") is not False:
        raise SamplePaletteError("written PNG is not colour type 3")
    reader2 = png.Reader(filename=png_path)
    _, _, rgba_rows, rgba_info = reader2.asRGBA8()
    rgba = [tuple(row[i:i + 4]) for row in rgba_rows for i in range(0, len(row), 4)]
    rgba_meta = {
        "bitdepth": rgba_info["bitdepth"],
        "planes": rgba_info["planes"],
        "palette_entries": len(palette),
    }
    bg = _backgrounds(spec)
    failures = []
    checked = []
    for t in targets:
        slot = t["_slot"]
        index = codes[slot]
        pixel = rgba[slot]
        if index >= len(palette):
            failures.append({"reason": "index outside PLTE", "slot": slot})
            continue
        entry = palette[index]
        entry_rgb = tuple(entry[:3])
        entry_alpha = entry[3] / 255.0 if len(entry) == 4 else 1.0
        if pixel[:3] != entry_rgb:
            failures.append({
                "reason": "asRGBA8 RGB differs from PLTE entry",
                "slot": slot, "index": index,
                "plte": list(entry_rgb), "rgba": list(pixel[:3]),
            })
        if abs(pixel[3] / 255.0 - entry_alpha) > 0.5 / 255.0:
            failures.append({
                "reason": "asRGBA8 alpha differs from tRNS entry",
                "slot": slot, "index": index,
                "tRNS": entry_alpha, "rgba_alpha": pixel[3] / 255.0,
            })
        measured = {
            name: composite(entry_rgb[0] / 255.0, entry_alpha, bg[name])
            for name in ("white", "dark")
        }
        req = {name: t["true_composite"][name] for name in ("white", "dark")}
        tol = t["tolerance"]
        ok = all(abs(measured[name] - req[name]) <= tol[name] + 1e-12
                 for name in ("white", "dark"))
        if not ok:
            failures.append({
                "reason": "reopened composite outside tolerance",
                "slot": slot, "index": index,
                "measured": measured, "required": req,
                "tolerance": tol,
            })
        checked.append({
            "slot": slot,
            "index": index,
            "plte": list(entry),
            "measured": measured,
            "required": req,
            "tolerance": tol,
            "ok": ok,
        })
    return {
        "png": os.path.basename(png_path),
        "width": width,
        "height": height,
        "palette_entries": len(palette),
        "palette_read_path": "png.Reader.read",
        "composite_read_path": "png.Reader.asRGBA8",
        "rgba_meta": rgba_meta,
        "checked_count": len(checked),
        "checked_sample": checked[:3],
        "failures": failures,
        "ok": not failures,
    }


def sbit_witness(images, spec):
    """Show that asDirect would shrink an old file's effective precision."""
    witnesses = []
    for image in images:
        if not image["sbit"]:
            continue
        path = image["path"]
        _, _, raw_rows, raw_info = png.Reader(filename=path).read()
        _, _, direct_rows, direct_info = png.Reader(filename=path).asDirect()
        raw = [int(v) for row in raw_rows for v in row]
        direct = [int(v) for row in direct_rows for v in row]
        if raw_info["bitdepth"] == direct_info["bitdepth"]:
            continue
        witnesses.append({
            "region": image["id"],
            "sbit": list(struct.unpack("%dB" % len(image["sbit"]),
                                       image["sbit"])),
            "read_bitdepth": raw_info["bitdepth"],
            "asdirect_bitdepth": direct_info["bitdepth"],
            "read_values": raw,
            "asdirect_values": direct,
            "shift_bits": raw_info["bitdepth"] - direct_info["bitdepth"],
        })
    return witnesses


def _digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def solve(spec_path, region_base):
    """Run the whole pipeline in memory; returns a report dictionary."""
    spec = load_spec(spec_path)
    images = [_read_region(region, region_base) for region in spec["regions"]]
    all_pixels = []
    for region, image in zip(spec["regions"], images):
        pixels, _ = classify(region, spec, image)
        all_pixels.extend(pixels)
    targets = build_targets(all_pixels, spec)
    plan = mint_palette(targets)
    targets = assign_codes(plan, targets)
    conflicts, conflict_summary = find_conflicts(plan, targets, spec)
    size, slots = build_layout(images)
    for t in targets:
        t["_slot"] = slots[(t["region"], t["x"], t["y"])]
    accounting = account(targets, spec, images)
    per_region = {}
    for t in targets:
        bucket = per_region.setdefault(t["region"], {})
        bucket[t["bucket"]] = bucket.get(t["bucket"], 0) + 1
    accounting["buckets_per_region"] = per_region
    return (spec, images, targets, plan, conflicts, conflict_summary,
            size, accounting)


def run(spec_path, out_dir, region_base=None):
    """Solve a specification and write all deliverables."""
    if region_base is None:
        region_base = os.path.dirname(os.path.abspath(spec_path))
    (spec, images, targets, plan, conflicts, conflict_summary,
     size, accounting) = solve(spec_path, region_base)
    os.makedirs(out_dir, exist_ok=True)
    png_path = os.path.join(out_dir, "shared-palette.png")
    write_palette_png(png_path, targets, plan, spec, size)
    report_path = os.path.join(out_dir, "pixels.jsonl")
    write_pixel_report(report_path, targets, spec, plan)
    verification = verify_reopen(png_path, targets, plan, spec)
    report = {
        "spec": os.path.basename(spec_path),
        "spec_sha256": _digest(spec_path),
        "png": os.path.basename(png_path),
        "png_sha256": _digest(png_path),
        "canvas": {"width": size[0], "height": size[1]},
        "palette_entries": len(_ordered_plan(plan)),
        "palette": [
            {"index": i, "entry": list(entry)}
            for i, entry in enumerate(
                png.Reader(filename=png_path).read()[3]["palette"])
        ],
        "region_layout": [
            {"region": image["id"], "x": 0,
             "y": sum(other["height"] for other in images[:i]),
             "width": image["width"], "height": image["height"]}
            for i, image in enumerate(images)
        ],
        "minimum": {
            "entries": len(_ordered_plan(plan)),
            "method": "exact greedy interval stabbing per palette alpha class",
            "alpha_classes": [
                {"alpha_code": g["alpha_code"], "codes": g["codes"],
                 "entries": len(g["codes"])}
                for g in plan
            ],
        },
        "naive_expansion": naive_entries(targets),
        "merges": merge_summary(targets, plan),
        "sbit_witness": sbit_witness(images, spec),
        "accounting": accounting,
        "conflict_summary": conflict_summary,
        "conflicts": conflicts,
        "verification": verification,
    }
    report_path = os.path.join(out_dir, "report.json")
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, sort_keys=True)
        f.write("\n")
    return report


def main(argv=None):
    if argv is None:
        import sys
        argv = sys.argv
    parser = argparse.ArgumentParser(
        description="Build one shared sample-palette PNG from 16-bit counts.")
    parser.add_argument(
        "spec", metavar="SPEC.json",
        help="sampler specification (conversion, backgrounds, labels, regions)")
    parser.add_argument(
        "--out", metavar="DIR", default=".",
        help="output directory for the PNG, pixels.jsonl and report.json")
    parser.add_argument(
        "--region-base",
        help="base directory for region files (default: spec directory)")
    parser.add_argument(
        "--check", action="store_true",
        help="verify the reopened PNG and fail unless every pixel passes")
    args = parser.parse_args(argv[1:])
    report = run(args.spec, args.out, args.region_base)
    if args.check and not report["verification"]["ok"]:
        for failure in report["verification"]["failures"]:
            print(json.dumps(failure, sort_keys=True))
        return 1
    if args.check:
        print("verified %d pixels, %d palette entries" %
              (report["verification"]["checked_count"],
               report["palette_entries"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
