"""Translate model preferences between the local directory and Magpie's save operation."""

from mobe.core.runtime.ports import ModelProviderError


def project_efforts(row, item, levels):
    kept = row.get("kept", [])
    if not isinstance(kept, list) or any(level not in levels for level in kept):
        return
    if len(set(levels)) != len(levels) or any(type(row.get(key, False)) is not bool for key in ("given", "reasonless")):
        return
    selected = kept if kept or row.get("given") else levels
    item["selectedEfforts"] = [] if row.get("reasonless") else [level for level in levels if level in selected]
    if row.get("given"):
        item["unknownEfforts"] = True


def _prepare(change, model):
    prefs = {}
    if "name" in change:
        label = change["name"]
        if (
            not isinstance(label, str) or len(label) > 512 or label.strip() != label
            or not label.isprintable() or "://" in label or label.startswith(("sk-", "Bearer "))
        ):
            raise ModelProviderError("invalid_target")
        prefs["name"] = label
    if "images" in change:
        if type(change["images"]) is not bool:
            raise ModelProviderError("invalid_target")
        if "images" not in model:
            raise ModelProviderError("change_unsupported")
        prefs["images"] = change["images"]
    if "resetImages" in change:
        if change["resetImages"] is not True or "images" in change or not model.get("imageOverride"):
            raise ModelProviderError("invalid_target")
        prefs["ownImages"] = True
    if "efforts" in change:
        levels = model.get("efforts")
        choices = change["efforts"]
        if "selectedEfforts" not in model:
            raise ModelProviderError("change_unsupported")
        if (
            not levels or not isinstance(choices, list)
            or not all(level in levels for level in choices) or len(set(choices)) != len(choices)
        ):
            raise ModelProviderError("invalid_target")
        if not choices and not model.get("unknownEfforts"):
            prefs["reasonless"] = True
        else:
            if not model["selectedEfforts"]:
                prefs["reasonless"] = False
            selected = [level for level in levels if level in choices]
            prefs["efforts"] = [] if selected == levels and not model.get("unknownEfforts") else selected
    return prefs


def apply_preferences(body, raw, models, changes):
    entries = {model["id"]: model for model in models}
    updates = {}
    outputs = {}
    seen = set()
    for change in changes:
        ident = change.get("id")
        if (
            not isinstance(ident, str) or ident == "*" or ident not in entries or ident in seen
            or len(change) < 2 or set(change) - {"id", "images", "resetImages", "name", "efforts", "output"}
        ):
            raise ModelProviderError("invalid_target")
        seen.add(ident)
        if prefs := _prepare(change, entries[ident]):
            updates[ident] = prefs
        if "output" in change:
            tokens = change["output"]
            if type(tokens) is not int or not 0 < tokens < 2**31:
                raise ModelProviderError("invalid_target")
            outputs[ident] = tokens
    if updates:
        body["modelPrefs"] = updates
    if outputs:
        existing = raw.get("outputs", {})
        if not isinstance(existing, dict) or any(type(value) is not int for value in existing.values()):
            raise ModelProviderError("change_unsupported")
        body["outputs"] = {**existing, **outputs}


def preferences_match(raw, detail, changes):
    if not changes:
        return True
    models = {model["id"]: model for model in detail.get("models", [])}
    for change in changes:
        ident = change["id"]
        model = models.get(ident)
        if model is None:
            return False
        if "name" in change:
            label = change["name"]
            if (label and model["name"] != label) or (not label and "defaultName" in model):
                return False
        if "images" in change and model.get("images") is not change["images"]:
            return False
        if "resetImages" in change and model.get("imageOverride") is not False:
            return False
        if "efforts" in change:
            if "selectedEfforts" not in model or set(model["selectedEfforts"]) != set(change["efforts"]):
                return False
        if "output" in change:
            outputs = raw.get("outputs")
            if not isinstance(outputs, dict) or outputs.get(ident) != change["output"]:
                return False
    return True
