"""Local human given names. Automatic allocation runs inside the creation transaction."""

import secrets

from .box_name_catalogue import NAMES
from .models import Container


def normalise(value):
    return value.strip().casefold()


class NameAllocator:
    def __init__(self, extra=()):
        self.used = {
            normalise(n)
            for n in Container.objects.values_list("random_name", flat=True)
        }
        self.used.update(normalise(n) for n in extra)
        self.pool = list(NAMES)
        secrets.SystemRandom().shuffle(self.pool)
        self.bases = set(NAMES)

    def allocate(self, preferred=""):
        # A proposed automatic name may have become unavailable since preview.
        base, _, suffix = preferred.rpartition(" ")
        allowed = preferred in self.bases or (
            base in self.bases and suffix.isdigit() and 2 <= int(suffix) <= 10**9
        )
        if allowed and normalise(preferred) not in self.used:
            name = preferred
        else:
            while self.pool and normalise(self.pool[-1]) in self.used:
                self.pool.pop()
            if self.pool:
                name = self.pool.pop()
            else:
                base = secrets.choice(NAMES)
                prefix = normalise(base) + " "
                suffixes = [
                    int(n[len(prefix) :])
                    for n in self.used
                    if n.startswith(prefix) and n[len(prefix) :].isdigit()
                ]
                name = f"{base} {max([1, *suffixes]) + 1}"
        self.used.add(normalise(name))
        return name
