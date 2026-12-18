"""The loopback fake Google of memorybench/slice_google.py serving the fixture slice over HTTP as
the holder calls it, malformed mail and events refused by file name, and the stash seal."""

import base64
import json
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "memorybench"))

import slice_google  # noqa: E402
import stash_seal  # noqa: E402
from slice_export import ExportError  # noqa: E402

FIXTURE = REPO / "tests" / "slice-fixture"
SLICE = FIXTURE / "slice"
NEWEST_FIRST = ["18ca6d4e1f2a3b03", "18ca4f2b7c8d9e02", "18ca3e5f0a1b2c01"]
BEARER = {"Authorization": f"Bearer {slice_google.ACCESS}"}


def call(google, path: str, headers=BEARER, form: dict | None = None) -> tuple[int, dict]:
    data = None if form is None else urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(f"http://127.0.0.1:{google.port}{path}", data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read())


def query(path: str, **params) -> str:
    return f"{path}?{urllib.parse.urlencode(params)}"


class Serves(unittest.TestCase):
    def setUp(self):
        self.google = slice_google.FakeGoogle(SLICE)
        self.addCleanup(self.google.__exit__, None, None, None)

    def test_the_stash_grant_gets_the_access_token_and_a_read_without_it_is_refused(self):
        grant = json.loads(slice_google.SECRETS["GOOGLE_OAUTH_TOKEN"])
        client = json.loads(slice_google.SECRETS["GOOGLE_OAUTH_CLIENT"])["web"]
        form = {"grant_type": "refresh_token", "refresh_token": grant["refresh_token"],
                "client_id": client["client_id"], "client_secret": client["client_secret"]}
        status, answer = call(self.google, "/token", {}, form)
        self.assertEqual((status, answer["access_token"]), (200, slice_google.ACCESS))
        self.assertEqual(set(answer["scope"].split()), set(grant["scope"].split()))
        self.assertEqual(call(self.google, "/token", {}, {**form, "refresh_token": "other"})[0], 400)
        self.assertEqual(call(self.google, slice_google.MESSAGES, {})[0], 401)

    def test_the_message_list_pages_newest_first_and_after_keeps_later_mail(self):
        status, first = call(self.google, query(slice_google.MESSAGES, maxResults=500, q="newer_than:30d"))
        self.assertEqual(status, 200)
        self.assertEqual([m["id"] for m in first["messages"]], NEWEST_FIRST[:2])
        _, last = call(self.google, query(slice_google.MESSAGES, maxResults=500, q="newer_than:30d",
                                          pageToken=first["nextPageToken"]))
        self.assertEqual([m["id"] for m in last["messages"]], NEWEST_FIRST[2:])
        self.assertNotIn("nextPageToken", last)
        # 2026-03-02T16:30:00+01:00, the newsletter's Date, is 1772465400
        _, later = call(self.google, query(slice_google.MESSAGES, q="after:1772465399"))
        self.assertEqual([m["id"] for m in later["messages"]], NEWEST_FIRST[:2])
        _, none = call(self.google, query(slice_google.MESSAGES, q="after:1772524967"))
        self.assertNotIn("messages", none)

    def test_a_raw_message_is_the_eml_file_dated_by_its_date_header(self):
        mid = "18ca6d4e1f2a3b03"
        status, answer = call(self.google, query(f"{slice_google.MESSAGES}/{mid}", format="raw"))
        self.assertEqual(status, 200)
        self.assertEqual(base64.urlsafe_b64decode(answer["raw"]), (SLICE / "mail" / f"{mid}.eml").read_bytes())
        self.assertEqual(answer["internalDate"], "1772524967000")
        self.assertTrue(answer["snippet"].startswith("Hi Marina, March 12 at 15:00 CET works for us."))
        _, minimal = call(self.google, query(f"{slice_google.MESSAGES}/{mid}", format="minimal"))
        self.assertNotIn("raw", minimal)
        self.assertEqual(call(self.google, f"{slice_google.MESSAGES}/0123")[0], 404)

    def test_events_list_the_last_version_of_each_event_then_sync_to_nothing_new(self):
        first_page = query(slice_google.EVENTS, maxResults=250, showDeleted="true", timeMin="2026-11-18T00:00:00Z")
        _, first = call(self.google, first_page)
        _, last = call(self.google, f"{first_page}&pageToken={first['nextPageToken']}")
        listed = first["items"] + last["items"]
        self.assertEqual([(e["id"], e["updated"]) for e in listed], [
            ("a1dockside0demo0312", "2026-03-02T09:20:11.000Z"),
            ("c3dockside0retro", "2026-03-02T09:47:30.000Z"),
            ("b2bubamara0open0doors", "2026-03-02T16:41:30.000Z"),
        ])
        self.assertEqual(listed[1]["start"], {"dateTime": "2026-03-13T14:00:00+01:00", "timeZone": "Europe/Belgrade"})
        self.assertEqual(listed[2]["start"], {"date": "2026-03-06"})
        token = last["nextSyncToken"]
        _, synced = call(self.google, query(slice_google.EVENTS, maxResults=250, showDeleted="true", syncToken=token))
        self.assertEqual((synced["items"], synced["nextSyncToken"]), ([], token))
        status, gone = call(self.google, query(slice_google.EVENTS, syncToken="sync-99"))
        self.assertEqual((status, gone["error"]["errors"][0]["reason"]), (410, "fullSyncRequired"))

    def test_every_archived_gmail_and_calendar_item_maps_back_to_its_slice_record(self):
        expected = {(e["source"], e["external_id"]) for e in map(json.loads, (FIXTURE / "expected.jsonl")
                    .read_text().splitlines()) if e["source"] in ("gmail", "calendar")}
        records = slice_google.records(SLICE)
        self.assertEqual(set(records), expected)
        self.assertEqual(records[("gmail", "18ca3e5f0a1b2c01")], {"file": "mail/18ca3e5f0a1b2c01.eml"})
        self.assertEqual(records[("calendar", "c3dockside0retro")], {
            "file": "calendar/events.json", "event": "c3dockside0retro", "updated": "2026-03-02T09:47:30.000Z"})


class Refuses(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.slice = tmp / "slice"
        shutil.copytree(SLICE, self.slice)

    def refused(self, needle: str) -> None:
        with self.assertRaises(ExportError) as caught:
            slice_google.FakeGoogle(self.slice)
        self.assertIn(needle, str(caught.exception))

    def test_a_malformed_eml_is_refused_with_its_file_named(self):
        bad = self.slice / "mail" / "18ca000000000004.eml"
        for content in (b"not a message at all\r\n", b"From: a@example.test\r\nSubject: s\r\n\r\nno date\r\n",
                        b"From: a@example.test\r\nDate: yesterday\r\n\r\nbody\r\n"):
            with self.subTest(content=content):
                bad.write_bytes(content)
                self.refused("mail/18ca000000000004.eml: ")
        bad.unlink()
        (self.slice / "mail" / "Not-Hex.eml").write_bytes((SLICE / "mail" / "18ca3e5f0a1b2c01.eml").read_bytes())
        self.refused("mail/Not-Hex.eml: ")

    def test_a_malformed_events_json_is_refused_with_its_file_named(self):
        events = self.slice / "calendar" / "events.json"
        good = json.loads(events.read_text())
        for content in ("[{", json.dumps({"items": good}), json.dumps([{"summary": "no id"}]),
                        json.dumps([{**good[0], "updated": "yesterday"}]), json.dumps(good + [good[3]])):
            with self.subTest(content=content[:40]):
                events.write_text(content)
                self.refused("calendar/events.json: ")


class Seal(unittest.TestCase):
    def test_aes_256_gcm_matches_the_gcm_specification_vector(self):
        # Test case 14 of McGrew and Viega's GCM specification: zero key, nonce and block.
        sealed = stash_seal.seal(bytes(32), bytes(12), b"", bytes(16))
        self.assertEqual(sealed.hex(), "cea7403d4d606b6e074ec5d3baf39d18d0d1c8a799996bf0265b98b5d48ab919")


if __name__ == "__main__":
    unittest.main()
