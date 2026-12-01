import io
import json
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import zxingcpp
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from PIL import Image
from pypdf import PdfReader

from .api import Problem
from .models import Container, Printer, PrintJob, Tag, TagBatch
from .printing import compact_result, definition, enqueue, png, printer_lock, work_once


class HouseholdPrintTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("packer")
        self.client.force_login(self.user)
        self.box = Container.objects.create(
            code="B007",
            name="Legacy label",
            random_name="Mabel",
            title="Kitchen utensils",
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        config = override_settings(
            ORIGIN="https://stash.example.org",
            DATA_DIR=Path(self.tmp.name),
            PRINT_TIME_ZONE="Australia/Sydney",
        )
        config.enable()
        self.addCleanup(config.disable)

    def post(self, path, payload, key=None):
        return self.client.post(
            "/api/print-jobs" + path,
            json.dumps(payload),
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=key or str(uuid.uuid4()),
        )

    def test_default_and_override_include_current_text_in_all_label_paths(self):
        ref = f"box:{self.box.pk}"
        label = definition(ref)
        job = self.post("", {"refs": [ref]}).json()
        self.assertEqual(job["labels"], [label] * 3)
        self.assertEqual(job["finishing"], "batch-half")
        for copies in (1, 4):
            job = self.post("", {"refs": [ref], "copies": copies}).json()
            self.assertEqual(len(job["labels"]), copies)
        for copies in (0, True, 21):
            self.assertEqual(
                self.post("", {"refs": [ref], "copies": copies}).status_code, 400
            )
        tag = Tag.objects.create(
            token="stabletoken",
            code="TAG7",
            container=self.box,
            batch=TagBatch.objects.create(name="sample"),
        )
        for ref, url in (
            (ref, label["url"]),
            ("tag:" + tag.token, definition("tag:" + tag.token)["url"]),
        ):
            current = definition(ref)
            self.assertEqual(
                (current["random_name"], current["title"]),
                ("Mabel", "Kitchen utensils"),
            )
            for tape in (18, 24):
                raster = png(current, tape)
                self.assertNotEqual(raster, png({**current, "title": ""}, tape))
                self.assertNotEqual(
                    raster, png({**current, "random_name": "Nigel"}, tape)
                )
                self.assertEqual(
                    [
                        x.text
                        for x in zxingcpp.read_barcodes(Image.open(io.BytesIO(raster)))
                    ],
                    [url],
                )
        for query, count in (("", 3), ("&copies=1", 1), ("&copies=4", 4)):
            response = self.client.get("/api/box-labels.pdf?codes=B007" + query)
            lines = (
                PdfReader(io.BytesIO(response.content))
                .pages[0]
                .extract_text()
                .splitlines()
            )
            for word in ("Mabel", "Kitchen utensils", "B007"):
                self.assertEqual([line.strip() for line in lines].count(word), count)
        self.assertEqual(
            self.client.get("/api/box-labels.pdf?codes=B007&copies=-1").status_code, 400
        )

    def test_room_follows_current_or_override_only_on_moving_labels(self):
        tag = Tag.objects.create(
            code="TAG7",
            container=self.box,
            batch=TagBatch.objects.create(name="sample"),
        )
        box_ref = f"box:{self.box.pk}"
        tag_ref = f"tag:{tag.token}"
        for designation, current, override, expected in (
            ("moving", "Kitchen", "", "Kitchen"),
            ("moving", "Kitchen", "Pantry", "Pantry"),
            ("storage", "Kitchen", "Pantry", ""),
            ("moving", "", "", ""),
        ):
            with self.subTest(
                designation=designation, current=current, override=override
            ):
                Container.objects.filter(pk=self.box.pk).update(
                    designation=designation, current_room=current, destination=override
                )
                for ref in (box_ref, tag_ref):
                    label = definition(ref)
                    self.assertEqual(label["room"], expected)
                    preview = self.client.get("/api/label-preview", {"ref": ref})
                    self.assertEqual(preview.content, png(label, 24))
                    if ref == box_ref:
                        self.assertEqual(
                            self.client.get("/api/label/B007").content, preview.content
                        )
                    for tape in (18, 24):
                        raster = png(label, tape)
                        self.assertEqual(
                            raster != png({**label, "room": ""}, tape), bool(expected)
                        )
                        self.assertEqual(
                            [
                                d.text
                                for d in zxingcpp.read_barcodes(
                                    Image.open(io.BytesIO(raster))
                                )
                            ],
                            [label["url"]],
                        )
                queued = self.post("", {"refs": [box_ref, tag_ref], "copies": 1}).json()
                self.assertEqual(
                    [label["room"] for label in queued["labels"]], [expected, expected]
                )
                sheet = self.client.get("/api/box-labels.pdf?codes=B007")
                words = [
                    x.strip()
                    for x in PdfReader(io.BytesIO(sheet.content))
                    .pages[0]
                    .extract_text()
                    .splitlines()
                ]
                self.assertEqual(
                    [line for line in words if line.startswith("Room: ")],
                    ["Room: " + expected] * 3 if expected else [],
                )
                for word in ("Mabel", "B007", "Kitchen utensils"):
                    self.assertEqual(words.count(word), 3)

    def test_current_reprint_resolves_legacy_snapshot_and_preserves_original(self):
        snapshot = {
            "code": "B007",
            "title": "Previous name",
            "url": "https://stash.example.org/c/B007",
        }
        j = enqueue(self.user, [snapshot, snapshot], "legacy")
        self.assertEqual(
            self.post(f"/{j.pk}", {"action": "reprint", "confirm": True}).status_code,
            409,
        )
        PrintJob.objects.filter(pk=j.pk).update(state="outcome_unknown")
        Container.objects.filter(pk=self.box.pk).update(current_room="Pantry")
        key = str(uuid.uuid4())
        payload = {"action": "reprint", "confirm": True, "copies": 2}
        repeated = self.post(f"/{j.pk}", payload, key).json()
        self.assertEqual(self.post(f"/{j.pk}", payload, key).json(), repeated)
        self.assertEqual(repeated["labels"], [definition(f"box:{self.box.pk}")] * 2)
        self.assertEqual(repeated["labels"][0]["room"], "Pantry")
        j.refresh_from_db()
        self.assertEqual(j.labels, [snapshot, snapshot])
        self.assertEqual(j.state, "outcome_unknown")

    def test_cleanup_on_local_day_boundary_retains_only_diagnostics_and_dedup(self):
        now = datetime(2026, 11, 30, 17, tzinfo=timezone.utc)  # Dec 1, 04:00 Sydney
        states = [
            "completed",
            "queued",
            "held",
            "failed",
            "sent_unconfirmed",
            "outcome_unknown",
            "cancelled",
            "sending",
        ]
        for i, state in enumerate(states):
            job = enqueue(self.user, [definition("test")], f"archived-{i}")
            PrintJob.objects.filter(pk=job.pk).update(
                state=state,
                created=now - timedelta(hours=1),
                result={
                    "BytesSent": 7,
                    "Observations": [{"Status": {"Type": "error", "ErrorInfo2": 4}}],
                },
            )
        current = enqueue(self.user, [definition("test")], "new")
        PrintJob.objects.filter(pk=current.pk).update(created=now, state="held")
        with (
            patch("inventory.printing.timezone.now", return_value=now),
            patch("inventory.printing.bridge") as bridge,
        ):
            self.assertFalse(work_once())
            self.assertFalse(work_once())
            bridge.assert_not_called()
        self.assertEqual(
            Printer.objects.get(pk=1).last_cleanup.isoformat(), "2026-12-01"
        )
        archive = PrintJob.objects.filter(archived=True)
        self.assertEqual(archive.count(), len(states))
        for index, original in enumerate(states):
            row = archive.get(source_key=f"archived-{index}")
            self.assertEqual(row.labels, [])
            self.assertEqual(row.result["BytesSent"], 7)
            self.assertNotIn("Observations", row.result)
            expected = {
                "queued": "cancelled",
                "held": "cancelled",
                "sending": "outcome_unknown",
            }.get(original, original)
            self.assertEqual(row.state, expected)
            self.assertEqual(
                enqueue(self.user, [definition("test")], row.source_key).pk, row.pk
            )
            self.assertEqual(
                self.post(f"/{row.pk}", {"action": "resume"}).status_code, 404
            )
        self.assertEqual(
            [x["id"] for x in self.client.get("/api/print-jobs").json()["jobs"]],
            [str(current.pk)],
        )

    def test_active_sender_cannot_be_interrupted_by_cleanup(self):
        job = enqueue(self.user, [definition("test")], "active")
        PrintJob.objects.filter(pk=job.pk).update(state="sending")
        with printer_lock(), self.assertRaises(Problem):
            work_once()
        job.refresh_from_db()
        self.assertEqual(job.state, "sending")
        self.assertFalse(job.archived)

    def test_queue_explains_transport_separately_from_physical_output(self):
        job = enqueue(self.user, [definition("test")] * 6, "transport")
        error = "write tcp 192.0.2.1:42123->192.0.2.2:9100: i/o timeout"
        counts = {
            "PagesPlanned": 6,
            "BytesEncoded": 3300,
            "PagesConfirmed": 0,
            "StatusType": 2,
            "ErrorBytes": [0, 4],
        }
        for state, raw, evidence, heading, words in (
            (
                "outcome_unknown",
                error,
                {"BytesSent": 2800, "PagesSent": 5},
                "Send interrupted",
                "complete data for 5 of 6 labels",
            ),
            (
                "outcome_unknown",
                error,
                {"BytesSent": 40, "PagesSent": 0},
                "Send interrupted",
                "complete data for 0 of 6 labels",
            ),
            (
                "outcome_unknown",
                "",
                {"BytesSent": 3300, "PagesSent": 6},
                "Sent to printer",
                "sent data for all 6 labels",
            ),
            (
                "outcome_unknown",
                "write tcp 192.0.2.2:9100: connection reset by peer",
                {"BytesSent": 3300, "PagesSent": 6},
                "Check printer and labels",
                "connection closed with an error",
            ),
            (
                "outcome_unknown",
                "",
                {"BytesSent": 3300, "PagesSent": 6, "Reason": "transfer_timeout"},
                "Check printer and labels",
                "connection timed out",
            ),
            (
                "sent_unconfirmed",
                "",
                {"BytesSent": 3300, "PagesSent": 6, "Reason": "reserved_status"},
                "Sent to printer",
                "did not confirm",
            ),
            (
                "outcome_unknown",
                "cover open",
                {"BytesSent": 3300, "PagesSent": 6, "Reason": "device_error"},
                "Check printer and labels",
                "Close the cassette cover",
            ),
            (
                "failed",
                "Load the selected width of laminated TZe tape.",
                {},
                "Could not start",
                "Load the selected width",
            ),
            (
                "outcome_unknown",
                "",
                {
                    "BytesSent": 3300,
                    "PagesSent": 6,
                    "StatusType": "turned-off",
                    "ErrorBytes": [0, 0],
                },
                "Check printer and labels",
                "Check the printer’s power",
            ),
            (
                "outcome_unknown",
                "",
                {
                    "BytesSent": 3300,
                    "PagesSent": 6,
                    "StatusType": 4,
                    "ErrorBytes": [0, 0],
                },
                "Check printer and labels",
                "Check the printer’s power",
            ),
            (
                "completed",
                "Physical output confirmed by Packer",
                {},
                "Checked by household",
                "checked every physical label",
            ),
            (
                "completed",
                "Printer reported completion after this job.",
                {"PagesConfirmed": 6},
                "Confirmed by printer",
                "printer reported",
            ),
        ):
            with self.subTest(state=state, evidence=evidence):
                PrintJob.objects.filter(pk=job.pk).update(
                    state=state, detail=raw, result={**counts, **evidence}
                )
                data = self.client.get("/api/print-jobs").json()["jobs"][0]
                self.assertEqual(data["state_label"], heading)
                self.assertIn(words, data["detail"])
                self.assertNotIn("192.0.2.", json.dumps(data))
                if raw == error:
                    self.assertIn("timed out", data["detail"])
                job.refresh_from_db()
                self.assertEqual(job.detail, raw)
        PrintJob.objects.filter(pk=job.pk).update(
            state="outcome_unknown", result={}, detail=error
        )
        data = self.client.get("/api/print-jobs").json()["jobs"][0]
        self.assertIn("lost track", data["detail"])
        self.assertNotIn("192.0.2.", json.dumps(data))

    def test_printer_report_separates_reserved_sample_from_actionable_fault(self):
        printer, _ = Printer.objects.get_or_create(pk=1)
        frame = {"MediaWidthMM": 24, "Type": 2, "ErrorInfo1": 0, "ErrorInfo2": 4}
        for sample, words in (
            (frame, "also reports after successful prints"),
            (
                {**frame, "ErrorInfo2": 16, "Errors": ["cover-open"]},
                "Close the cassette cover",
            ),
            ({**frame, "ErrorInfo1": 1, "ErrorInfo2": 4}, "reported a problem"),
            ({**frame, "Type": 0, "ErrorInfo2": 0}, "reported no fault"),
            ({"Type": 4, "Phase": 0}, "turning off"),
            ({"Type": "turned-off", "Phase": "editing"}, "turning off"),
            ({"Type": 6, "Phase": 1}, "was printing"),
            ({"Type": "phase-change", "Phase": "printing"}, "was printing"),
            ({}, "Could not reach"),
        ):
            with self.subTest(sample=sample):
                printer.status = {
                    "detail": "read tcp 192.0.2.1:9100: timeout",
                    "status": {"Status": sample},
                }
                printer.save()
                data = self.client.get("/api/printer").json()
                self.assertIn(words, data["status"]["detail"])
                self.assertNotIn("192.0.2.", json.dumps(data))
                if "Phase" in sample:
                    public = data["status"]["status"]["Status"]
                    self.assertEqual(public["Type"], sample["Type"])
                    self.assertEqual(public["Phase"], sample["Phase"])
        diagnostic = {
            "Reason": "reserved_status",
            "ReservedStatus": "02/00/04",
            "ReservedReports": 8,
        }
        self.assertEqual(compact_result(diagnostic), diagnostic)
