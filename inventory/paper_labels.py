"""A4 paper labels: saved box identities, vector QR modules, selectable copies."""

import io
from functools import lru_cache
from pathlib import Path

import qrcode
import reportlab
from django.conf import settings
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

MARGIN = 10 * mm
CELL_W = 47.5 * mm
CELL_H = (297 - 20) / 6 * mm
QR_SIZE = 27 * mm


@lru_cache(maxsize=1)
def fonts():
    pdfmetrics.registerFont(
        TTFont("StashLabel", str(settings.BASE_DIR / "static/vendor/label-font.ttf"))
    )
    pdfmetrics.registerFont(
        TTFont(
            "StashLabelBold", str(Path(reportlab.__file__).parent / "fonts/VeraBd.ttf")
        )
    )
    return "StashLabel"


def box_label(box):
    return {
        "code": box.code,
        "random_name": box.random_name,
        "title": box.title,
        "room": box.future_room if box.designation == "moving" else "",
        "ref": "box:" + str(box.pk),
        "url": settings.ORIGIN + "/c/" + box.code,
    }


def qr_matrix(url):
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M, border=4, box_size=1
    )
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    if QR_SIZE / len(matrix) < 0.4 * mm:
        raise ValueError("The box URL is too long for this compact paper layout")
    return matrix


def fit_text(value, font, size, width, minimum=9):
    value = " ".join(value.split())
    while size > minimum and pdfmetrics.stringWidth(value, font, size) > width:
        size -= 0.5
    if pdfmetrics.stringWidth(value, font, size) > width:
        while value and pdfmetrics.stringWidth(value + "…", font, size) > width:
            value = value[:-1]
        value += "…"
    return value, size


def render_pdf(boxes, title="Stash box labels", sample=False, copies=3):
    if not boxes:
        raise ValueError("Choose at least one box")
    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4, pageCompression=1)
    pdf.setTitle(title)
    pdf.setAuthor("Stash Conductor")
    font = fonts()
    labels = [box_label(box) for box in boxes]
    if type(copies) is not int or not 1 <= copies <= 20:
        raise ValueError("Choose 1 to 20 copies")
    # Reuse one vector form per QR, even for large repeated print runs.
    for label_index, label in enumerate(labels):
        matrix = qr_matrix(label["url"])
        unit = QR_SIZE / len(matrix)
        label["form"] = f"qr{label_index}"
        pdf.beginForm(label["form"], 0, 0, QR_SIZE, QR_SIZE)
        path = pdf.beginPath()
        for row, values in enumerate(matrix):
            for col, dark in enumerate(values):
                if dark:
                    path.rect(col * unit, (len(matrix) - row - 1) * unit, unit, unit)
        pdf.drawPath(path, fill=1, stroke=0)
        pdf.endForm()
    cells = [label for label in labels for _ in range(copies)]
    pages = (len(cells) + 23) // 24
    for page in range(pages):
        pdf.setFillColorRGB(0, 0, 0)
        pdf.setFont(font, 7)
        heading = (
            "SAMPLE ONLY · Temporary test boxes"
            if sample
            else "Stash Conductor · A4 · Actual size or 100% · Single sided"
        )
        pdf.drawString(MARGIN, A4[1] - 6 * mm, heading)
        pdf.drawRightString(A4[0] - MARGIN, 5 * mm, f"{page + 1} / {pages}")
        for cell, label in enumerate(cells[page * 24 : (page + 1) * 24]):
            x = MARGIN + (cell % 4) * CELL_W
            y = A4[1] - MARGIN - (cell // 4 + 1) * CELL_H
            # Boundaries are well outside QR and text clear areas. Empty cells stay empty.
            pdf.setStrokeColorRGB(0.75, 0.75, 0.75)
            pdf.setLineWidth(0.25)
            pdf.rect(x, y, CELL_W, CELL_H, stroke=1, fill=0)
            pdf.setFillColorRGB(0, 0, 0)
            name, size = fit_text(label["random_name"], font, 14, CELL_W - 6 * mm)
            pdf.setFont(font, size)
            pdf.drawCentredString(x + CELL_W / 2, y + CELL_H - 5 * mm, name)
            code, size = fit_text(
                label["code"], "StashLabelBold", 10, CELL_W - 6 * mm, 7
            )
            pdf.setFont("StashLabelBold", size)
            pdf.drawCentredString(x + CELL_W / 2, y + CELL_H - 9 * mm, code)
            two_captions = bool(label["title"] and label["room"])
            pdf.saveState()
            pdf.translate(
                x + (CELL_W - QR_SIZE) / 2, y + (9.5 if two_captions else 7.5) * mm
            )
            pdf.doForm(label["form"])
            pdf.restoreState()
            if label["title"]:
                caption, size = fit_text(label["title"], font, 10, CELL_W - 5 * mm, 8)
                pdf.setFont(font, size)
                pdf.drawCentredString(
                    x + CELL_W / 2, y + (6 if two_captions else 3) * mm, caption
                )
            if label["room"]:
                room, size = fit_text(
                    "Room: " + label["room"], "StashLabelBold", 9.5, CELL_W - 5 * mm, 8
                )
                pdf.setFont("StashLabelBold", size)
                pdf.drawCentredString(
                    x + CELL_W / 2, y + (2 if two_captions else 3) * mm, room
                )
        pdf.showPage()
    pdf.save()
    return output.getvalue()
