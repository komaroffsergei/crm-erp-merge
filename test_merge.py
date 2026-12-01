import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import merge


def lead(key, phone=None, email=None, amount=300, status="active", date="2026-10-01T10:00:00Z"):
    return dict(id=key, name=key, phone=phone, email=email, amount=amount,
                updated_at=date, status=status)


def customer(key, phones, emails, amount):
    return dict(code=key, full_name=key, changed="2026-10-04T10:00:00Z",
                contacts=dict(phones=phones, emails=emails), balance=amount)


class Reconciliation(unittest.TestCase):
    def test_chain_across_sources_latest_name_and_threshold(self):
        left = lead("L", "8 (999) 111-22-33", amount=70)
        right = lead("R", email=" B@X.ru ", amount=30)
        bridge = customer("C", ["9991112233"], ["b@x.ru"], 100)
        result = merge.report([left, right], [bridge])
        self.assertEqual(result["clients"], [dict(name="C", phones=["+79991112233"],
            emails=["b@x.ru"], sources=["crm", "erp"], amount=200)])
        self.assertEqual(result["stats"]["duplicates_merged"], 2)
        self.assertEqual(result, merge.report([right, left], [bridge]))

    def test_spam_and_no_contacts_excluded_before_merging(self):
        rows = [lead("A", "8 (999) 111-22-33"), lead("B", email="x@y.ru"),
                lead("spam", "9991112233", "x@y.ru", status="spam"), lead("empty", "123")]
        result = merge.report(rows, [])
        self.assertEqual(result["stats"], dict(crm_fetched=4, erp_fetched=0,
            records_dropped=2, duplicates_merged=0, unique_clients=2))

    def test_shared_phone_and_email_removed_even_when_clients_survive(self):
        shared_phone = [lead(str(i), "84951234567", f"a{i}@x.ru") for i in range(3)]
        shared_email = [lead(str(i+3), f"900000000{i}", "info@test.ru") for i in range(3)]
        result = merge.report(shared_phone + shared_email, [])
        self.assertEqual(len(result["clients"]), 6)
        for client in result["clients"]:
            self.assertNotIn("+74951234567", client["phones"])
            self.assertNotIn("info@test.ru", client["emails"])

    def test_three_occurrences_can_belong_to_one_person(self):
        rows = [lead("A", "89991112233", "a@x.ru"), lead("B", email="a@x.ru")]
        erp = customer("C", ["9991112233"], ["a@x.ru"], 100)
        self.assertEqual(merge.report(rows, [erp])["clients"][0]["emails"], ["a@x.ru"])

    def test_duplicates_counted_before_small_amount_filter(self):
        rows = [lead("A", email="a@x.ru", amount=50), lead("B", email="a@x.ru", amount=149)]
        result = merge.report(rows, [])
        self.assertEqual(result["clients"], [])
        self.assertEqual(result["stats"]["duplicates_merged"], 1)
        self.assertEqual(result["stats"]["records_dropped"], 0)

    def test_international_prefix(self):
        self.assertIsNone(merge.phone("+9991112233"))

    def test_no_partial_publish(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "result"
            output.write_bytes(b"previous")
            with patch.object(merge, "fetch", side_effect=OSError), self.assertRaises(OSError):
                merge.build(output, "test")
            self.assertEqual(output.read_bytes(), b"previous")

    def test_pagination_validates_metadata(self):
        for number in (-1, 0):
            raw = json.dumps(dict(page=1, total=1, total_pages=number, items=[{"id":"x"}]))
            with self.subTest(number=number), patch.object(merge, "urlopen", return_value=io.BytesIO(raw.encode())):
                with self.assertRaises(ValueError):
                    merge.fetch("crm", "test")

    def test_null_source_id_rejected(self):
        raw = b'{"page":1,"total":1,"total_pages":1,"items":[{"id":null}]}'
        with patch.object(merge, "urlopen", return_value=io.BytesIO(raw)), self.assertRaises(ValueError):
            merge.fetch("crm", "test")

    def test_authenticated_requests_do_not_follow_redirects(self):
        self.assertIsNone(merge.NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.org"))

    def test_exact_fractional_json(self):
        value = Decimal("210.12345678901234567")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result"
            with patch.object(merge, "fetch", side_effect=lambda s,t: [lead("A", email="a@x.ru", amount=value)] if s=="crm" else []):
                merge.build(path, "test")
            self.assertEqual(json.loads(path.read_bytes(), parse_float=Decimal)["clients"][0]["amount"], value)


if __name__ == "__main__":
    unittest.main()
