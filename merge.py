"""Build the public CRM/ERP report with Python 3.11+."""
import argparse
import json
import os
import re
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    """Only the configured source may receive the authentication header."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


urlopen = build_opener(NoRedirect()).open


def fetch(source, token):
    def page(number):
        url = f"https://test.ooobs.ru/api/v3/{source}?page={number}"
        with urlopen(Request(url, headers={"X-Auth-Token": token}), timeout=15) as response:
            data = json.load(response, parse_float=Decimal)
        if data["page"] != number:
            raise ValueError(f"{source}: unexpected page")
        return data

    first = page(1)
    count = first["total_pages"]
    if type(count) is not int or count < 0 or (count == 0 and first["total"] != 0):
        raise ValueError(f"{source}: invalid page count")
    rows = list(first["items"])
    for number in range(2, first["total_pages"] + 1):
        data = page(number)
        if (data["total"], data["total_pages"]) != (first["total"], first["total_pages"]):
            raise ValueError(f"{source}: pagination changed")
        rows.extend(data["items"])
    key = "id" if source == "crm" else "code"
    ids = {row[key] for row in rows}
    if None in ids or "" in ids or len(rows) != first["total"] or len(ids) != len(rows):
        raise ValueError(f"{source}: incomplete or repeated records")
    return rows


def phone(value):
    text = (value or "").strip()
    if not re.fullmatch(r"\+?[0-9() .-]+", text):
        return None
    digits = re.sub(r"[^0-9]", "", text)
    if text.startswith("+") and not re.fullmatch(r"7[0-9]{10}", digits):
        return None
    if re.fullmatch(r"(?:[78])?[0-9]{10}", digits):
        return "+7" + digits[-10:]
    return None


@dataclass(frozen=True)
class Row:
    key: tuple
    name: str
    changed: datetime
    amount: Decimal
    contacts: frozenset


def normalize(source, item):
    if source == "crm":
        if item["status"] == "spam":
            return None
        key, name, changed, amount = (item[k] for k in ("id", "name", "updated_at", "amount"))
        phones, emails = [item["phone"]], [item["email"]]
    else:
        key, name, changed, amount = (item[k] for k in ("code", "full_name", "changed", "balance"))
        phones, emails = (item["contacts"][k] for k in ("phones", "emails"))
    contacts = {("phone", n) for raw in phones if (n := phone(raw))}
    for raw in emails:
        email = (raw or "").strip().lower()
        if re.fullmatch(r"[^@\s]+@[^@\s]+", email):
            contacts.add(("email", email))
    if contacts:
        return Row((source, key), name, datetime.fromisoformat(changed),
                   Decimal(str(amount)), frozenset(contacts))
    return None


def groups(size, owners, excluded):
    parent = list(range(size))

    def root(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for contact, ids in owners.items():
        if contact not in excluded:
            for i in ids[1:]:
                parent[root(i)] = root(ids[0])
    return [root(i) for i in range(size)]


def report(crm, erp):
    rows = [r for source, items in (("crm", crm), ("erp", erp))
            for item in items if (r := normalize(source, item))]
    owners = defaultdict(list)
    for i, row in enumerate(rows):
        for contact in row.contacts:
            owners[contact].append(i)
    shared = set()
    for contact, ids in owners.items():
        if len(ids) >= 3:
            independent = groups(len(rows), owners, {contact})
            if len({independent[i] for i in ids}) >= 3:
                shared.add(contact)
    components = defaultdict(list)
    for label, row in zip(groups(len(rows), owners, shared), rows):
        components[label].append(row)

    clients = []
    for members in components.values():
        amount = sum(row.amount for row in members)
        if amount < 200:
            continue
        contacts = sorted(set.union(*(set(r.contacts) for r in members)) - shared)
        latest = max(members, key=lambda row: (row.changed, row.key))
        clients.append(dict(name=latest.name,
                            phones=[v for k, v in contacts if k == "phone"],
                            emails=[v for k, v in contacts if k == "email"],
                            amount=amount,
                            sources=sorted({r.key[0] for r in members})))
    clients.sort(key=lambda c: (c["name"], c["phones"], c["emails"], c["amount"], c["sources"]))
    return dict(clients=clients, stats=dict(crm_fetched=len(crm), erp_fetched=len(erp),
                records_dropped=len(crm) + len(erp) - len(rows),
                duplicates_merged=len(rows) - len(components), unique_clients=len(clients)))


def encode_json(value):
    """Serialize decimals as exact JSON numbers and escape strings with stdlib."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("amount must be finite")
        return format(value, "f")
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + encode_json(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(encode_json(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def build(path, token):
    with ThreadPoolExecutor(2) as pool:
        crm, erp = pool.map(lambda s: fetch(s, token), ("crm", "erp"))
    result = report(crm, erp)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        temporary.write_text(encode_json(result) + "\n", encoding="utf-8")
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return result["stats"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, nargs="?", default=Path("result.json"))
    print(json.dumps(build(parser.parse_args().output, os.environ["OOOBS_TOKEN"])))
