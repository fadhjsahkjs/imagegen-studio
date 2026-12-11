"""Ordered recipe and request differences for both clients."""

import json
from collections import defaultdict, deque
from itertools import zip_longest

from fastapi import APIRouter, Depends, Request

from .auth import require_actor
from .common import database, invalid
from .runs import revision_detail, run_detail

router = APIRouter(dependencies=[Depends(require_actor)])


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def change(before, after, **where):
    return where | {"change": "added" if before is None else "removed" if after is None else "modified",
                    "before": before, "after": after}


def change_kind(a, b, key):
    return "added" if key not in a else "removed" if key not in b else "modified"


def literal_diff(a, b):
    a, b = a or {}, b or {}
    fields_a, fields_b = a.get("body", {}), b.get("body", {})
    parts_a, parts_b = a.get("parts", []), b.get("parts", [])
    fields = [{"field": key, "change": change_kind(fields_a, fields_b, key),
               "before": fields_a.get(key), "after": fields_b.get(key)}
              for key in dict.fromkeys([*fields_a, *fields_b])
              if key not in fields_a or key not in fields_b or not same(fields_a[key], fields_b[key])]
    fields.extend(change(before, after, ordinal=ordinal, field=(after or before)["name"])
                  for ordinal, (before, after) in enumerate(zip_longest(parts_a, parts_b)) if not same(before, after))
    image_a = [part for part in parts_a if part["name"] == "image[]"]
    image_b = [part for part in parts_b if part["name"] == "image[]"]
    return {"endpoint_changed": a.get("endpoint") != b.get("endpoint"),
            "encoding_changed": a.get("encoding") != b.get("encoding"), "field_changes": fields,
            "image_changes": [change(before, after, ordinal=i) for i, (before, after) in
                              enumerate(zip_longest(image_a, image_b)) if not same(before, after)]}


def ref_diff(a, b):
    available = defaultdict(deque)
    for ref in a:
        available[ref["asset_sha"]].append(ref)
    result = []
    for after in b:
        matches = available[after["asset_sha"]]
        before = matches.popleft() if matches else None
        if before != after:
            fields = [key for key in ("ordinal", "role", "instruction") if before and before[key] != after[key]]
            item = change(before, after, ordinal=after["ordinal"], changed_fields=fields)
            if fields == ["ordinal"]:
                item["change"] = "moved"
            result.append(item)
    result.extend(change(before, None, ordinal=before["ordinal"], changed_fields=[])
                  for matches in available.values() for before in matches)
    return sorted(result, key=lambda item: item["ordinal"])


def prompt(literal):
    if literal["encoding"] == "json":
        return literal["body"].get("prompt")
    return tuple(part["value"] for part in literal["parts"] if part["name"] == "prompt" and "value" in part)


@router.get("/diff")
def diff(request: Request, revision_a: str | None = None, revision_b: str | None = None,
         run_a: str | None = None, run_b: str | None = None):
    with database(request) as db:
        if revision_a and revision_b and run_a is None and run_b is None:
            a, b = revision_detail(db, revision_a), revision_detail(db, revision_b)
            return {"revision_a": a, "revision_b": b, "prompt_changed": a["prompt"] != b["prompt"],
                    "intent_changed": a["intent"] != b["intent"], "change_note_changed": a["change_note"] != b["change_note"],
                    "refs_changes": ref_diff(a["refs"], b["refs"]),
                    "base_literal_diff": literal_diff(a["base_literal"], b["base_literal"])}
        if run_a and run_b and revision_a is None and revision_b is None:
            a, b = run_detail(db, run_a), run_detail(db, run_b)
            pa, pb = prompt(a["literal"]), prompt(b["literal"])
            # A single multipart prompt and the same JSON prompt are equivalent.
            pa = pa[0] if isinstance(pa, tuple) and len(pa) == 1 else pa
            pb = pb[0] if isinstance(pb, tuple) and len(pb) == 1 else pb
            return {"run_a": a, "run_b": b, "same_revision": a["revision_id"] == b["revision_id"],
                    "model_changed": a["model_key"] != b["model_key"], "prompt_changed": not same(pa, pb),
                    **literal_diff(a["literal"], b["literal"])}
    raise invalid("请提供两条修订 ID 或两条运行 ID")
