"""Numeric range used by the original box allocator and its repair migrations."""

import re

BOX_NUMBER_LIMIT = 10**18


def next_box_number(codes, saved=1):
    numbers = {
        int(code[1:])
        for code in codes
        if re.fullmatch(r"B\d+", code) and int(code[1:]) < BOX_NUMBER_LIMIT
    }
    candidate = max(
        saved if saved < BOX_NUMBER_LIMIT else 1, max(numbers, default=0) + 1
    )
    if candidate >= BOX_NUMBER_LIMIT:
        # A manual legacy code already occupies the top of the supported range.
        return next(n for n in range(1, BOX_NUMBER_LIMIT) if n not in numbers)
    return candidate
