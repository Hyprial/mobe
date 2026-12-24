"""Pure helpers: compare two readings of the message history, and make a copy of a wheel without the macOS signing repair."""
import base64, copy, hashlib, zipfile

FIELDS = ("messageId", "from", "to", "createdAtMs", "sha256")


class Unreadable(Exception):
    pass


def entry_record(entry):
    """The compared fields of one history entry. A missing field is an error, because two missing fields would look equal."""
    if entry.get("bodyOmitted"):
        raise Unreadable("body omitted: %s" % entry["bodyOmitted"])
    body = entry.get("message")
    if not isinstance(body, str) or not body:
        raise Unreadable("entry %s has no text" % entry.get("messageId"))
    record = {k: entry.get(k) for k in FIELDS[:-1]}
    missing = [k for k, v in record.items() if v in (None, "", [])]
    if missing:
        raise Unreadable("entry without %s" % missing)
    return dict(record, sha256=hashlib.sha256(body.encode()).hexdigest())


def compare(before, after, added=None):
    """Differences between two {conversation: [records in order]}. added: {conversation: number of new entries allowed at the end}."""
    if not before or not any(before.values()):
        return ["nothing was recorded before, so nothing is proved"]
    added, found = added or {}, []
    for name in sorted(set(before) | set(after)):
        old, new = before.get(name, []), after.get(name)
        if new is None:
            found.append("%s: conversation is gone (%d messages)" % (name, len(old)))
            continue
        if len(new) != len(old) + added.get(name, 0):
            found.append("%s: %d messages before, %d now, %d expected" % (name, len(old), len(new), len(old) + added.get(name, 0)))
        for at, (a, b) in enumerate(zip(old, new)):
            changed = [k for k in FIELDS if a[k] != b[k]]
            if changed:
                found.append("%s: message %d differs in %s" % (name, at + 1, ", ".join(changed)))
    return found


def compare_misses(before):
    """Damage copies of the reading; return the damages that compare() does not notice. Must be empty."""
    name = next(k for k, v in before.items() if len(v) > 1)
    missed = []
    for label in ("text", "time", "sender", "order", "lost message", "extra message", "lost conversation"):
        bad = copy.deepcopy(before)
        rows = bad[name]
        if label == "text":
            rows[0]["sha256"] = "0" * 64
        elif label == "time":
            rows[0]["createdAtMs"] += 1
        elif label == "sender":
            rows[0]["from"] += "x"
        elif label == "order":
            rows[0], rows[1] = rows[1], rows[0]
        elif label == "lost message":
            rows.pop()
        elif label == "extra message":
            rows.append(dict(rows[0]))
        else:
            del bad[name]
        if not compare(before, bad):
            missed.append(label)
    return missed


def wheel_version(path):
    with zipfile.ZipFile(path) as z:
        meta = next(n for n in z.namelist() if n.endswith(".dist-info/METADATA"))
        lines = z.read(meta).decode().splitlines()
    return next(l.split(":", 1)[1].strip() for l in lines if l.startswith("Version:"))


def without_repair(source, target):
    """Copy a wheel, removing only the call that signs the installed Python again (mobe/cli/__init__.py)."""
    member, call = "mobe/cli/__init__.py", b"\nensure_loadable_libraries()\n"
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        text = z.read(member)
        if text.count(call) != 1:
            raise ValueError("this wheel does not call the signing repair exactly once")
        changed = text.replace(call, b"\n")
        digest = base64.urlsafe_b64encode(hashlib.sha256(changed).digest()).rstrip(b"=").decode()
        for info in z.infolist():
            data = z.read(info)
            if info.filename == member:
                data = changed
            elif info.filename.endswith(".dist-info/RECORD"):
                rows = data.decode().splitlines()
                rows = ["%s,sha256=%s,%d" % (member, digest, len(changed)) if r.startswith(member + ",") else r for r in rows]
                data = ("\n".join(rows) + "\n").encode()
            out.writestr(info, data)
