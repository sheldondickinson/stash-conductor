"""One server allocation path for ordinary, scanned and bulk boxes."""

import re

from django.db import connection

from .models import BoxCode, BoxSequence, Container


def next_number():
    # Include permanent reservations even if their boxes have since been archived.
    codes = Container.objects.values_list("code", flat=True).union(
        BoxCode.objects.values_list("code", flat=True)
    )
    numbers = {int(c[1:]) for c in codes if re.fullmatch(r"B\d+", c)}
    saved = (
        BoxSequence.objects.filter(pk=1).values_list("next_number", flat=True).first()
        or 1
    )
    # Releases before 0006 could seed a valid SQLite integer beyond the allocation range.
    limit = 10**18
    candidate = max(
        saved if saved < limit else 1,
        max((n for n in numbers if n < limit), default=0) + 1,
    )
    if candidate >= limit:
        candidate = next(n for n in range(1, limit) if n not in numbers)
    return candidate


def reserve_code(explicit=""):
    from .api import Problem, text

    if not connection.in_atomic_block:
        raise RuntimeError("Box allocation requires a transaction")
    seq, _ = BoxSequence.objects.select_for_update().get_or_create(pk=1)
    seq.next_number = next_number()
    code = text(explicit, 24).upper() or f"B{seq.next_number:03d}"
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,23}", code):
        raise Problem("Use a short code with letters and numbers")
    if re.fullmatch(r"B\d+", code) and int(code[1:]) >= 10**18:
        raise Problem("That box number is too large")
    if (
        Container.objects.filter(code=code).exists()
        or BoxCode.objects.filter(pk=code).exists()
    ):
        raise Problem("That box code has already been used", 409)
    BoxCode.objects.create(code=code)
    if re.fullmatch(r"B\d+", code):
        seq.next_number = max(seq.next_number, int(code[1:]) + 1)
    seq.save()
    return code


def create_box(payload, allocator=None):
    from .api import photo, text
    from .box_names import NameAllocator
    from .moving import apply_box

    code = reserve_code(payload.get("code", ""))
    allocator = allocator or NameAllocator()
    random_name = allocator.allocate(text(payload.get("proposed_name", ""), 160))
    box = Container(
        code=code,
        random_name=random_name,
        location=text(payload.get("location", ""), 300),
    )
    apply_box(box, payload)
    box.name = box.title or random_name  # Compatibility for older readers.
    box.photo = photo(payload.get("photo", ""))
    box.save()
    return box
