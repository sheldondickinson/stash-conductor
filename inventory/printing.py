"""PT-P750W label rendering and durable, conservative print queue."""

import base64
import io
import json
import subprocess
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import qrcode
from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps

from .api import Problem, api, owner, revision, text
from .models import Container, Printer, PrintJob, Tag
from .moving import tdata
from .paper_labels import box_label

HEIGHTS = {18: 112, 24: 128}
CUTS = ("single-full", "single-half", "batch-half")


def definition(ref, title=False):
    if ref == "test":
        return {
            "ref": ref,
            "code": "TEST",
            "random_name": "Mabel",
            "title": "Sample box",
            "room": "Kitchen",
            "url": settings.ORIGIN + "/",
        }
    kind, code = ref.split(":", 1)
    if kind == "tag":
        t = Tag.objects.select_related("container").get(token=code)
        if t.state != "active":
            raise Problem("Retired or lost tags cannot be printed")
        box = (
            box_label(t.container)
            if t.container
            else {"random_name": "", "title": "", "room": ""}
        )
        return {
            **box,
            "ref": ref,
            "code": t.code,
            "box_code": box.get("code", ""),
            "url": tdata(t)["url"],
        }
    if kind == "box":
        return box_label(Container.objects.get(pk=code))
    raise Problem("Choose a box or tag")


def label_image(label, tape=24):
    if tape not in HEIGHTS:
        raise Problem("QR labels require 18 or 24 mm TZe tape")
    h = HEIGHTS[tape]
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=4
    )
    qr.add_data(label["url"])
    qr.make(fit=True)
    modules = len(qr.get_matrix())
    scale = h // modules
    if scale < 2:
        raise Problem("This URL is too long for a readable QR on this tape")
    qr.box_size = scale
    pic = qr.make_image(fill_color="black", back_color="white").convert("1")
    width = (
        round(80 * 180 / 25.4) - 28
    )  # Maximum layout width, excluding two 2 mm feeds. Trim spare length below.
    im = Image.new("1", (width, h), 1)
    im.paste(pic, (0, (h - pic.height) // 2))
    draw = ImageDraw.Draw(im)
    fontpath = settings.BASE_DIR / "static/vendor/label-font.ttf"

    def font(size):
        return (
            ImageFont.truetype(str(fontpath), size)
            if fontpath.exists()
            else ImageFont.load_default(size=size)
        )

    x = pic.width + 8

    def line(value, y, size, minimum):
        value = " ".join(value.split())
        room = width - x - 4
        while size > minimum and draw.textlength(value, font=font(size)) > room:
            size -= 1
        face = font(size)
        if draw.textlength(value, font=face) > room:
            while value and draw.textlength(value + "…", font=face) > room:
                value = value[:-1]
            value += "…"
        draw.text((x, y), value, font=face, fill=0, anchor="lt")

    name = label.get("random_name", "")
    title = label.get("title", "")
    # Snapshots created before boxes had titles stored the display name in title.
    if "random_name" not in label:
        name, title = title, ""
    room = label.get("room", "")
    code = label["code"]
    if label.get("box_code"):
        code += " · " + label["box_code"]
    if title and room:
        line(name or label["code"], 4, 27, 18)
        line(title, h // 4 + 5, 21, 16)
        line("Room: " + room, h // 2 + 5, 21, 16)
        line(code, h - 22, 17, 13)
    else:
        line(name or label["code"], 7, 32, 18)
        caption = "Room: " + room if room else title
        if caption:
            line(caption, h // 2 - 9, 24, 16)
        line(code if name or caption else "Stash Conductor", h - 26, 19, 13)
    # Remove unused trailing tape without scaling the text or QR. Keep the
    # complete QR square, including its four module quiet zone, and a small
    # clear edge after the rightmost printed text. Preview, export and queued
    # printing all use these same pixels and dimensions.
    ink = ImageOps.invert(im.convert("L")).getbbox()
    end = min(width, max(pic.width, ink[2] + 4))
    return im.crop((0, 0, end, h))


def png(label, tape):
    f = io.BytesIO()
    label_image(label, tape).save(f, "PNG", dpi=(180, 180))
    return f.getvalue()


@contextmanager
def printer_lock():
    import fcntl

    with (settings.DATA_DIR / "printer.lock").open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Problem("Printer is busy. Try again shortly.", 409)
        try:
            yield f.fileno()
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def bridge(request, *, lock_fd=None):
    executable = settings.PRINT_BRIDGE
    if not executable or not Path(executable).is_file():
        return {"state": "failed", "detail": "Print bridge is not installed"}
    if request["action"] != "prepare" and not Path(settings.PRINTER_CONFIG).is_file():
        return {
            "state": "failed",
            "detail": "Brother connection has not been configured. Ask the owner to connect the PT-P750W.",
        }
    try:
        result = subprocess.run(
            [executable, settings.PRINTER_CONFIG],
            input=json.dumps(request),
            text=True,
            capture_output=True,
            pass_fds=(lock_fd,) if lock_fd is not None else (),
            timeout=40 + 12 * len(request.get("images", [])),
            check=False,
        )
        result = json.loads(result.stdout)
        if result.get("state") not in (
            "observed",
            "prepared",
            "completed",
            "sent_unconfirmed",
            "outcome_unknown",
            "failed",
        ):
            raise ValueError()
        return result
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return {
            "state": "outcome_unknown" if request["action"] == "print" else "failed",
            "detail": "Print service did not return a reliable result. No automatic retry.",
        }


def printer_advice(detail):
    # Project known diagnostics into household copy. A transport exception can
    # contain both socket addresses, so never pass its text to the browser.
    detail = detail.lower().replace("-", " ")
    for pattern, advice in (
        ("load the selected width", "Load the selected width of laminated TZe tape."),
        ("cassette cannot be cut", "Use a cassette that supports the selected cut."),
        ("no media", "Load a tape cassette."),
        ("end of media", "Replace the empty tape cassette."),
        ("wrong media", "Check the tape type and width."),
        ("cover open", "Close the cassette cover."),
        ("cutter jam", "Check the cutter for a jam."),
        ("overheating", "Let the printer cool down."),
        ("not ready", "Wait for the printer to become ready."),
        ("confirm the printer was ready", "Wait for the printer to become ready."),
        ("turned off", "Check the printer’s power."),
        ("configuration", "Ask the owner to check the printer connection settings."),
        ("not been configured", "Ask the owner to connect the printer."),
        ("not installed", "Ask the owner to check the print service."),
        ("unexpected printer model", "Ask the owner to check the selected printer."),
    ):
        if pattern in detail:
            return advice
    return ""


def household_printer_status(report):
    if not report:
        return {"state": "unchecked", "detail": "The printer has not been checked yet."}
    frame = report.get("status", {}).get("Status", {})
    advice = printer_advice(report.get("detail", ""))
    if not frame:
        return {
            "state": "failed",
            "detail": advice
            or "Could not reach the printer. Check its power and connection.",
        }
    errors = frame.get("Errors") or []
    advice = advice or printer_advice(" ".join(errors))
    prefix = f"{frame['MediaWidthMM']} mm tape. " if frame.get("MediaWidthMM") else ""
    if advice:
        detail = advice
    elif (
        frame.get("Type") in (2, "error")
        and frame.get("ErrorInfo1", 0) == 0
        and frame.get("ErrorInfo2") == 4
        and not errors
    ):
        detail = (
            "The printer returned a status it also reports after successful prints."
        )
    elif (
        errors
        or frame.get("Type") in (2, "error")
        or frame.get("ErrorInfo1")
        or frame.get("ErrorInfo2")
    ):
        detail = "The printer reported a problem. Check its lights and cassette."
    elif frame.get("Type") in (4, "turned-off"):
        detail = "The printer reported it was turning off."
    elif frame.get("Phase") in (1, "printing"):
        detail = "The printer reported it was printing."
    else:
        detail = "The printer reported no fault."
    public_frame = {
        key: frame[key]
        for key in ("MediaWidthMM", "Type", "Phase", "ErrorInfo1", "ErrorInfo2")
        if isinstance(frame.get(key), int)
    }
    if frame.get("Type") in (
        "reply",
        "completed",
        "error",
        "exit-if",
        "turned-off",
        "notification",
        "phase-change",
    ):
        public_frame["Type"] = frame["Type"]
    if frame.get("Phase") in ("editing", "printing"):
        public_frame["Phase"] = frame["Phase"]
    return {
        "state": "observed",
        "detail": prefix + detail,
        "status": {"Status": public_frame},
    }


def pdata(p):
    return {
        "name": p.name,
        "tape_mm": p.tape_mm,
        "finishing": p.finishing,
        "revision": p.revision,
        "configured": Path(settings.PRINTER_CONFIG).is_file(),
        "status": household_printer_status(p.status),
        "last_check": p.last_check.isoformat() if p.last_check else None,
        "print_height_mm": round(HEIGHTS[p.tape_mm] * 25.4 / 180, 2),
        "dpi": 180,
        "cleanup_time": "04:00",
        "cleanup_zone": settings.PRINT_TIME_ZONE,
    }


@api
def printer(r):
    p, _ = Printer.objects.get_or_create(pk=1)
    if r.method == "GET":
        return pdata(p)
    if r.method != "POST":
        raise Problem("POST required", 405)
    data = r.payload
    if data.get("action") == "check":
        with printer_lock() as lock_fd:
            p.status = bridge({"action": "status"}, lock_fd=lock_fd)
        p.last_check = timezone.now()
        p.save(update_fields=["status", "last_check"])
        return pdata(p)
    owner(r)
    revision(p, data)
    if data.get("tape_mm") not in HEIGHTS or data.get("finishing") not in CUTS:
        raise Problem("Use 18 or 24 mm TZe tape and a supported cut option")
    p.tape_mm = data["tape_mm"]
    p.finishing = data["finishing"]
    p.revision += 1
    p.save()
    return pdata(p)


def household_job_status(j):
    if j.state == "queued":
        return (
            "Queued",
            "Stash accepted this job. You can cancel it until sending starts.",
        )
    if j.state == "sending":
        return (
            "Sending",
            "Stash is checking the printer, sending labels or waiting for its reply.",
        )
    if j.state == "held":
        return "On hold", "Resume when you are ready to print."
    if j.state == "cancelled":
        return "Cancelled", "Stash cancelled this job before sending it."
    if j.state == "completed":
        if j.detail.startswith("Physical output confirmed by "):
            return (
                "Checked by household",
                "A household member checked every physical label.",
            )
        return "Confirmed by printer", "The printer reported that this job finished."
    if j.state == "failed":
        advice = (
            printer_advice(j.detail) or "Check the printer’s power, lights and tape."
        )
        return "Could not start", "No label data was sent. " + advice

    result = j.result
    size, written = result.get("BytesEncoded"), result.get("BytesSent")
    sent, planned = result.get("PagesSent"), result.get("PagesPlanned")
    reason = result.get("Reason")
    raw = j.detail.lower()
    timed_out = reason == "transfer_timeout" or any(
        word in raw for word in ("timeout", "timed out", "deadline exceeded")
    )
    transfer_fault = reason in ("transfer_timeout", "transfer_error") or (
        not reason
        and j.state == "outcome_unknown"
        and any(
            word in raw
            for word in (
                "write tcp",
                "close tcp",
                "connection reset",
                "broken pipe",
                "reset by peer",
            )
        )
    )
    status_type = result.get("StatusType")
    power_off = status_type in (4, "turned-off")
    device_fault = (
        power_off
        or reason == "device_error"
        or (
            status_type in (2, "error")
            and result.get("ErrorBytes") not in (None, [0, 4])
        )
    )
    device_advice = (
        "Check the printer’s power."
        if power_off
        else printer_advice(j.detail) or "Check the printer’s lights and tape."
    )
    counts_known = (
        isinstance(planned, int)
        and isinstance(sent, int)
        and 0 <= sent <= planned
        and planned > 0
    )
    bytes_known = (
        isinstance(size, int)
        and isinstance(written, int)
        and 0 <= written <= size
        and size > 0
    )
    if (bytes_known and written < size) or (
        not bytes_known and counts_known and sent < planned
    ):
        progress = (
            f"Stash sent the complete data for {sent} of {planned} labels."
            if counts_known
            else "Stash sent only part of the job."
        )
        cause = (
            "The connection timed out."
            if timed_out
            else "The connection was interrupted."
        )
        if device_fault:
            cause = device_advice
        return (
            "Send interrupted",
            progress + " " + cause + " Check which labels came out.",
        )
    if (
        (bytes_known and written == size)
        or (counts_known and sent == planned)
        or j.state == "sent_unconfirmed"
    ):
        progress = (
            f"Stash sent data for all {planned} labels."
            if counts_known and planned > 1
            else "Stash sent all the label data."
        )
        if device_fault or transfer_fault:
            advice = device_advice
            if transfer_fault and not device_fault:
                advice = (
                    "The printer connection timed out."
                    if timed_out
                    else "The printer connection closed with an error."
                )
            return (
                "Check printer and labels",
                progress + " " + advice + " Check which labels came out.",
            )
        return (
            "Sent to printer",
            progress
            + " The printer did not confirm every label. If your strip is complete, you’re done.",
        )
    return (
        "Check printed labels",
        "Stash lost track of this job. Check which labels came out before printing again.",
    )


def jdata(j):
    state_label, detail = household_job_status(j)
    return {
        "id": str(j.id),
        "labels": j.labels,
        "tape_mm": j.tape_mm,
        "finishing": j.finishing,
        "state": j.state,
        "state_label": state_label,
        "detail": detail,
        "created": j.created.isoformat(),
    }


def enqueue(actor, labels, key, tape=None, finishing=None):
    existing = PrintJob.objects.filter(source_key=key).first()
    if existing:
        return existing
    p, _ = Printer.objects.get_or_create(pk=1)
    tape = tape or p.tape_mm
    finishing = finishing or p.finishing
    if len(labels) > 50 or not labels:
        raise Problem("Choose 1 to 50 labels")
    if (
        PrintJob.objects.filter(
            archived=False, state__in=["queued", "sending", "held"]
        ).count()
        >= 100
    ):
        raise Problem("Print queue is full")
    for x in labels:
        label_image(x, tape)
    return PrintJob.objects.create(
        actor=actor, source_key=key, labels=labels, tape_mm=tape, finishing=finishing
    )


def copy_count(value):
    if type(value) is not int or not 1 <= value <= 20:
        raise Problem("Choose 1 to 20 copies per label")
    return value


def legacy_ref(snapshot):
    path = urlsplit(snapshot["url"]).path
    if path.startswith("/c/"):
        box = Container.objects.get(code=path[3:])
        return "box:" + str(box.pk)
    if path.startswith("/t/"):
        return "tag:" + path[3:]
    if path == "/" and snapshot["code"] == "TEST":
        return "test"
    raise Problem("Open the box or tag to print its current label", 409)


@api
def jobs(r, pk=None):
    if r.method == "GET":
        return {
            "jobs": [
                jdata(j)
                for j in PrintJob.objects.filter(archived=False).order_by("-created")[
                    :100
                ]
            ]
        }
    if r.method != "POST":
        raise Problem("POST required", 405)
    p = r.payload
    if pk:
        j = PrintJob.objects.get(pk=pk, archived=False)
        action = p.get("action")
        if action == "cancel":
            if j.state not in ("queued", "held"):
                raise Problem("Only labels not yet sending can be cancelled", 409)
            j.state = "cancelled"
            j.detail = "Cancelled before sending"
            j.save()
            return jdata(j)
        if action == "resume":
            if j.state != "held":
                raise Problem("This job is not held", 409)
            j.state = "queued"
            j.created = timezone.now()
            j.save()
            return jdata(j)
        if action == "confirm":
            if j.state not in ("sent_unconfirmed", "outcome_unknown"):
                raise Problem("This job does not need confirmation", 409)
            if p.get("confirm") is not True:
                raise Problem("Confirm that you inspected all physical labels")
            j.state = "completed"
            j.detail = "Physical output confirmed by " + (
                r.user.first_name or r.user.username
            )
            j.save()
            return jdata(j)
        if action == "reprint":
            if p.get("confirm") is not True:
                raise Problem("Inspect the printer first, then confirm another copy")
            if j.state in ("queued", "held", "sending"):
                raise Problem("This job is still active", 409)
            copies = copy_count(p.get("copies", 3))
            unique = {}
            for snapshot in j.labels:
                ref = snapshot.get("ref") or legacy_ref(snapshot)
                if ref not in unique:
                    unique[ref] = definition(ref)
            return jdata(
                enqueue(
                    r.user,
                    [label for label in unique.values() for _ in range(copies)],
                    "reprint:" + str(r.user.pk) + ":" + r.headers["Idempotency-Key"],
                    j.tape_mm,
                    j.finishing,
                )
            )
        raise Problem("Unknown print action")
    copies = copy_count(p.get("copies", 3))
    refs = p.get("refs", [])
    if not isinstance(refs, list) or not refs or len(refs) * copies > 50:
        raise Problem("Choose at most 50 labels and 1 to 20 copies")
    labels = []
    for ref in refs:
        label = definition(text(ref, 100))
        labels.extend([label] * copies)
    return jdata(
        enqueue(
            r.user,
            labels,
            "user:" + str(r.user.pk) + ":" + r.headers["Idempotency-Key"],
        )
    )


@api
def preview(r):
    p, _ = Printer.objects.get_or_create(pk=1)
    data = definition(r.GET.get("ref", "test"), r.GET.get("title") == "1")
    raw = png(data, p.tape_mm)
    if r.GET.get("format") == "svg":
        im = label_image(data, p.tape_mm)
        width = im.width * 25.4 / 180
        height = im.height * 25.4 / 180
        content = f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{width + 4}mm" height="{p.tape_mm}mm" viewBox="0 0 {width + 4} {p.tape_mm}"><rect width="100%" height="100%" fill="white"/><image x="2" y="{(p.tape_mm - height) / 2}" width="{width}" height="{height}" xlink:href="data:image/png;base64,{base64.b64encode(raw).decode()}"/></svg>'
        out = HttpResponse(content, content_type="image/svg+xml")
        out["Content-Disposition"] = 'attachment; filename="stash-label.svg"'
        return out
    out = HttpResponse(raw, content_type="image/png")
    if r.GET.get("download"):
        out["Content-Disposition"] = 'attachment; filename="stash-label.png"'
    return out


def clear_previous_day(now):
    # Called inside the worker's process lock and claim transaction, including
    # the first tick after downtime. A job crossing the cutoff finishes first.
    zone = ZoneInfo(settings.PRINT_TIME_ZONE)
    local = now.astimezone(zone)
    day = local.date() if local.hour >= 4 else local.date() - timedelta(days=1)
    printer, _ = Printer.objects.get_or_create(pk=1)
    if printer.last_cleanup == day:
        return
    cutoff = datetime.combine(day, time(4), tzinfo=zone)
    old_jobs = PrintJob.objects.filter(archived=False, created__lt=cutoff).exclude(
        state="sending"
    )
    for job in old_jobs.iterator():
        # Keep the unique source key forever (including station callbacks).
        # Retain compact troubleshooting fields separately from the visible queue.
        job.result = compact_result(job.result)
        if job.state in ("queued", "held"):
            job.state = "cancelled"
            job.detail = "Daily cleanup before sending"
        job.archived = True
        job.labels = []
        job.save(update_fields=["archived", "labels", "result", "state", "detail"])
    printer.last_cleanup = day
    printer.save(update_fields=["last_cleanup"])


def compact_result(result):
    summary = {
        k: result[k]
        for k in (
            "BytesEncoded",
            "BytesSent",
            "PagesPlanned",
            "PagesSent",
            "PagesConfirmed",
            "Completion",
            "StatusType",
            "ErrorBytes",
            "Polls",
            "Reason",
            "ReservedReports",
            "ReservedStatus",
        )
        if k in result
    }
    observations = result.get("Observations") or []
    if observations:
        last = observations[-1].get("Status", {})
        summary["StatusType"] = last.get("Type")
        summary["ErrorBytes"] = [last.get("ErrorInfo1"), last.get("ErrorInfo2")]
    return summary


def work_once():
    # The process lock spans claim, physical send and result persistence, including status checks.
    with printer_lock() as lock_fd:
        with transaction.atomic():
            # A previous worker died after claim: never resend automatically.
            PrintJob.objects.filter(state="sending").update(
                state="outcome_unknown",
                detail="Worker stopped while sending. Inspect physical output before reprinting.",
            )
            clear_previous_day(timezone.now())
            PrintJob.objects.filter(
                archived=False,
                state="queued",
                created__lt=timezone.now() - timedelta(hours=1),
            ).update(
                state="held",
                detail="Held after more than one hour. Resume deliberately.",
            )
            j = (
                PrintJob.objects.filter(archived=False, state="queued")
                .order_by("created")
                .first()
            )
            if not j:
                return False
            j.state = "sending"
            j.detail = "Sending to Brother"
            j.save()
        images = [base64.b64encode(png(x, j.tape_mm)).decode() for x in j.labels]
        result = bridge(
            {
                "action": "print",
                "images": images,
                "tape_mm": j.tape_mm,
                "finishing": j.finishing,
            },
            lock_fd=lock_fd,
        )
        with transaction.atomic():
            j.state = result["state"]
            j.detail = result.get("detail", "")[:500]
            j.result = compact_result(result.get("result", {}))
            j.save()
            if result.get("status"):
                p, _ = Printer.objects.get_or_create(pk=1)
                p.status = {
                    "state": "observed",
                    "status": result["status"],
                    "detail": result.get("status_detail", ""),
                }
                p.last_check = timezone.now()
                p.save(update_fields=["status", "last_check"])
        return True
