import json
import uuid

from django.contrib.auth.models import User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase, TransactionTestCase

from .box_names import NAMES
from .models import Container, Event, Location, Tag


class HouseholdBoxTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("packer", is_staff=True)
        self.client.force_login(self.user)

    def post(self, route, **payload):
        return self.client.post(
            "/api/" + route,
            json.dumps(payload),
            content_type="application/json",
            HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
        )

    def test_packing_choices_starters_and_saved_sources_are_distinct(self):
        def choices(route="/api/containers"):
            return self.client.get(route).json()["packing_choices"]

        starters = choices()
        self.assertIn("Books", starters["categories"])
        self.assertIn("Bathroom", starters["rooms"])
        self.assertEqual(starters["locations"], [])
        house = Location.objects.create(code="L1", name="New place")
        shelf = Location.objects.create(
            code="L2", name="Cedar shelf", parent=house, notes="Private location note"
        )
        Location.objects.create(code="L3", name="CEDAR SHELF")
        Location.objects.create(code="L4", name="kitchen")
        Location.objects.create(code="L5", name="Music room")
        box = self.post(
            "containers",
            category="books",
            current_room="Music Room",
            destination="Loft",
            physical_location_id=str(shelf.id),
            designation="storage",
        ).json()["created"][0]["record"]
        self.post(
            "containers",
            category="Model kits",
            current_room="LOFT",
            location="Behind the gate",
            designation="storage",
        )
        filtered = self.client.get("/api/containers?designation=moving").json()
        self.assertEqual(filtered["containers"], [])
        values = filtered["packing_choices"]
        self.assertEqual(choices(), values)
        self.assertEqual(
            values["categories"],
            sorted(
                (set(starters["categories"]) - {"Books"}) | {"books", "Model kits"},
                key=str.casefold,
            ),
        )
        self.assertEqual(
            values["rooms"],
            sorted(
                (set(starters["rooms"]) - {"Kitchen"})
                | {"kitchen", "Music Room", "Loft"},
                key=str.casefold,
            ),
        )
        self.assertEqual(values["locations"], ["Cedar shelf", "New place"])
        room = values["locations"][1]
        saved = self.post(
            "containers/" + box["id"],
            revision=box["revision"],
            current_room=room,
        ).json()["record"]
        self.assertEqual(saved["current_room"], room)
        self.assertEqual(saved["physical_location_id"], str(shelf.id))
        self.assertEqual(saved["future_room"], "Loft")
        self.assertIn(room, choices()["rooms"])
        self.assertNotIn(room, choices()["locations"])

    def test_packing_choices_include_all_saved_places(self):
        Location.objects.bulk_create(
            [Location(code=f"P{n:03}", name=f"Place {n:03}") for n in range(125)]
        )
        choices = self.client.get("/api/containers").json()["packing_choices"]
        self.assertEqual(choices["locations"], [f"Place {n:03}" for n in range(125)])

    def test_shared_box_title_category_designation_and_label_identity(self):
        box = self.post(
            "containers", title="Winter blankets", location="Garage shelf"
        ).json()["created"][0]["record"]
        name = box["random_name"]
        self.assertIn(name, NAMES)
        path = "containers/" + box["id"]
        response = self.post(
            path,
            revision=1,
            title="Bedding",
            category="Linen",
            designation="storage",
            physical_location_id=None,
        )
        self.assertEqual(response.status_code, 200, response.content)
        details = response.json()["record"]
        self.assertEqual(details["random_name"], name)
        self.assertEqual(details["location"], "Garage shelf")
        self.assertEqual(details["category"], "Linen")
        self.assertEqual(self.post(path, revision=1, title="Conflict").status_code, 409)
        self.assertEqual(
            self.post(path, revision=2, random_name="Changed").status_code, 400
        )
        self.assertEqual(
            self.post(path, revision=2, title="Two\nlines").status_code, 400
        )
        self.assertEqual(
            self.post(path, revision=2, designation="shipping").status_code, 400
        )
        self.assertEqual(
            self.client.get("/api/containers?designation=moving").json()["containers"],
            [],
        )
        self.assertEqual(
            self.client.get("/api/containers?designation=storage").json()["containers"],
            [details],
        )
        self.assertEqual(
            self.client.get("/api/moving-manifest?designation=storage").json()["boxes"][
                0
            ]["title"],
            "Bedding",
        )
        self.assertIn(
            b"Bedding",
            self.client.get(
                "/api/moving-manifest?format=csv&designation=storage"
            ).content,
        )
        corrected = self.post("undo/" + response.json()["event"]).json()["record"]
        for key in (
            "title",
            "random_name",
            "category",
            "designation",
            "code",
            "location",
        ):
            self.assertEqual(corrected[key], box[key])

    def test_current_and_future_rooms_follow_pin_relink_and_undo(self):
        box = self.post(
            "containers", current_room="Kitchen", location="Top shelf"
        ).json()["created"][0]["record"]
        route = "containers/" + box["id"]
        self.assertEqual(
            (
                box["current_room"],
                box["future_room"],
                box["future_room_override"],
                box["follows_current_room"],
            ),
            ("Kitchen", "Kitchen", None, True),
        )

        changes = [
            ({"current_room": "Study"}, ("Study", "Study", None, True)),
            ({"future_room_override": "Study"}, ("Study", "Study", "Study", False)),
            ({"current_room": "Hall"}, ("Hall", "Study", "Study", False)),
            ({"designation": "storage"}, ("Hall", "Study", "Study", False)),
            ({"future_room_override": None}, ("Hall", "Hall", None, True)),
        ]
        for patch, expected in changes:
            response = self.post(route, revision=box["revision"], **patch)
            self.assertEqual(response.status_code, 200, response.content)
            box = response.json()["record"]
            self.assertEqual(
                (
                    box["current_room"],
                    box["future_room"],
                    box["future_room_override"],
                    box["follows_current_room"],
                ),
                expected,
            )
            self.assertEqual(box["location"], "Top shelf")
        undone = self.post("undo/" + response.json()["event"]).json()["record"]
        self.assertEqual(
            (
                undone["current_room"],
                undone["future_room"],
                undone["follows_current_room"],
            ),
            ("Hall", "Study", False),
        )
        self.assertEqual(
            self.post(
                route, revision=undone["revision"], current_room="Two\nlines"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.post(route, revision=1, future_room_override="Other").status_code, 409
        )
        self.post("items", container_id=box["id"], title="Books")
        for term in ("Hall", "Study"):
            self.assertEqual(
                len(self.client.get("/api/items", {"q": term}).json()["items"]), 1
            )
        manifest = self.client.get("/api/moving-manifest").json()["boxes"][0]
        self.assertEqual(
            (manifest["current_room"], manifest["future_room"]), ("Hall", "Study")
        )
        exported = self.client.get("/api/export").json()["containers"][0]
        self.assertEqual(exported["future_room_override"], "Study")

    def test_bulk_and_scanned_boxes_accept_rooms_and_previous_destination_payloads(
        self,
    ):
        batch = self.post(
            "box-batches",
            request_id=str(uuid.uuid4()),
            count=2,
            current_room="Office",
            future_room_override="Library",
        ).json()
        for box in batch["boxes"]:
            self.assertEqual(
                (box["current_room"], box["future_room"], box["follows_current_room"]),
                ("Office", "Library", False),
            )
        tag = self.post("batches", count=1).json()["tags"][0]
        assigned = self.post(
            "tags/" + tag["token"], revision=1, create_box={"current_room": "Bedroom"}
        )
        box = Container.objects.get(pk=assigned.json()["tag"]["container_id"])
        self.assertEqual(box.future_room, "Bedroom")
        legacy = self.post(
            "containers", current_room="Office", destination="Attic"
        ).json()["created"][0]["record"]
        self.assertEqual(
            (
                legacy["future_room"],
                legacy["future_room_override"],
                legacy["follows_current_room"],
            ),
            ("Attic", "Attic", False),
        )
        normalized = self.post(
            "containers/" + legacy["id"], revision=1, future_room_override=""
        ).json()["record"]
        self.assertEqual(
            (normalized["future_room"], normalized["follows_current_room"]),
            ("Office", True),
        )

    def test_large_historical_sequence_and_reserved_codes_still_allow_creation(self):
        from .models import BoxCode, BoxSequence

        BoxSequence.objects.update_or_create(pk=1, defaults={"next_number": 2 * 10**18})
        BoxCode.objects.create(code="B012")
        self.assertEqual(
            self.post("containers").json()["created"][0]["record"]["code"], "B013"
        )
        self.post("containers", code="B999999999999999999")
        self.assertEqual(
            self.post("containers").json()["created"][0]["record"]["code"], "B001"
        )

    def test_fast_packing_counts_search_and_removal_keep_history(self):
        box = self.post(
            "containers", title="Crockery", category="Kitchen", designation="storage"
        ).json()["created"][0]["record"]
        path = "/api/containers/" + box["id"]
        for title, quantity in [("Plates", 12), ("Cups", None)]:
            response = self.post(
                "items", title=title, quantity=quantity, container_id=box["id"]
            )
            self.assertEqual(response.status_code, 200, response.content)
        item = response.json()["record"]
        item_path = "items/" + item["id"]
        self.assertEqual(self.client.get(path).json()["item_count"], 2)
        self.assertEqual(
            len(
                self.client.get(
                    "/api/items", {"q": box["random_name"], "designation": "storage"}
                ).json()["items"]
            ),
            2,
        )
        self.assertEqual(
            self.client.get("/api/items?q=Crockery&designation=moving").json()["items"],
            [],
        )
        other = User.objects.create_user("second-packer")
        self.client.force_login(other)
        edit = self.post(item_path, revision=1, action="edit", title="Mugs")
        self.assertEqual(edit.status_code, 200)
        self.assertEqual(
            self.post(item_path, revision=1, action="remove").status_code, 409
        )
        missing = self.post(item_path, revision=2, action="missing")
        self.assertEqual(missing.status_code, 200)
        self.assertEqual(self.client.get(path).json()["item_count"], 1)
        self.assertEqual(
            len(
                self.client.get("/api/items", {"container": box["id"]}).json()["items"]
            ),
            2,
        )
        removed = self.post(item_path, revision=3, action="remove")
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(
            len(
                self.client.get("/api/items", {"container": box["id"]}).json()["items"]
            ),
            1,
        )
        detail = self.client.get("/api/" + item_path).json()
        self.assertEqual(
            [h["action"] for h in detail["history"]],
            ["remove", "missing", "edit", "capture"],
        )
        self.post("undo/" + removed.json()["event"])
        restored = self.post(item_path, revision=5, action="return").json()["record"]
        self.assertEqual(restored["last_container_id"], box["id"])
        self.assertEqual(self.client.get(path).json()["item_count"], 2)

    def test_batch_preview_and_tag_creation_keep_independent_labels(self):
        preview = self.client.get("/api/box-preview?count=2").json()
        names = [p["random_name"] for p in preview["boxes"]]
        batch = self.post(
            "box-batches",
            request_id=str(uuid.uuid4()),
            count=2,
            titles={"1": "Linens"},
            proposed_names=names,
            designation="storage",
        ).json()
        self.assertEqual([b["random_name"] for b in batch["boxes"]], names)
        self.assertEqual([b["title"] for b in batch["boxes"]], ["", "Linens"])
        self.assertEqual(
            [b["designation"] for b in batch["boxes"]], ["storage", "storage"]
        )
        batch_id = self.client.get("/api/box-batches?q=Linens").json()["batches"][0][
            "id"
        ]
        self.assertEqual(batch["id"], batch_id)
        tag = self.post("batches", count=1).json()["tags"][0]
        result = self.post(
            "tags/" + tag["token"], revision=1, create_box={"name": "Holiday lights"}
        )
        self.assertEqual(result.status_code, 200)
        saved = Tag.objects.get(token=tag["token"])
        self.assertEqual(saved.container.title, "Holiday lights")
        self.assertIn(saved.container.random_name, NAMES)
        self.assertNotIn(saved.container.random_name, names)


class HouseholdBoxMigrationTests(TransactionTestCase):
    def test_existing_original_seed_is_not_rerun_and_oversized_counter_is_repaired(
        self,
    ):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        start = [("inventory", "0004_boxcode_boxsequence_boxbatch_boxbatchmember")]
        executor.migrate(start)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = executor.loader.project_state(start).apps
        Box = old.get_model("inventory", "Container")
        Code = old.get_model("inventory", "BoxCode")
        Sequence = old.get_model("inventory", "BoxSequence")
        Sequence.objects.all().delete()
        large_code = "B1234567890123456789"
        box = Box.objects.create(code=large_code, name="Rupert")
        Code.objects.create(code="B099")

        # Run the actual historical seed using its original migration graph.
        original = MigrationExecutor(connection)
        original.loader = MigrationLoader(connection, replace_migrations=False)
        original.migrate([("inventory", "0005_seed_box_allocator")])
        self.assertEqual(Sequence.objects.get().next_number, int(large_code[1:]) + 1)
        original.recorder.record_unapplied("inventory", "0005_bounded_box_allocator")

        upgraded = MigrationExecutor(connection)
        self.assertNotIn(
            "0005_bounded_box_allocator",
            [
                step.name
                for step, backward in upgraded.migration_plan(latest)
                if not backward
            ],
        )
        upgraded.migrate(latest)
        self.assertEqual(Sequence.objects.get().next_number, 100)
        self.assertEqual(
            set(Code.objects.values_list("code", flat=True)), {"B099", large_code}
        )
        self.assertEqual(Container.objects.get(pk=box.pk).random_name, "Rupert")

    def test_existing_data_and_oversized_codes_survive_full_upgrade(self):
        migration = MigrationExecutor(connection)
        latest = migration.loader.graph.leaf_nodes()
        start = [("inventory", "0004_boxcode_boxsequence_boxbatch_boxbatchmember")]
        migration.migrate(start)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        old = migration.loader.project_state(start).apps
        Box = old.get_model("inventory", "Container")
        place = "Top of cupboard"
        alice = Box.objects.create(
            code="B042",
            name="Alice",
            description="Free-form description",
            location=place,
        )
        custom = Box.objects.create(
            code="B12345678901234567890123",
            name="Glass\nornaments",
            destination="Home office",
        )
        unnamed = Box.objects.create(code="MANUAL", name="")
        actor = old.get_model("auth", "User").objects.create(username="packer")
        event = old.get_model("inventory", "Event").objects.create(
            entity="container",
            entity_id=str(custom.pk),
            action="create",
            actor=actor,
            after={"name": "Nigel"},
        )
        tag = old.get_model("inventory", "Tag").objects.create(
            container=custom,
            batch=old.get_model("inventory", "TagBatch").objects.create(
                name="Pre-existing"
            ),
            encoding="verified",
        )
        item = old.get_model("inventory", "Item").objects.create(
            title="Baubles", container=custom, last_container=custom
        )
        batch = old.get_model("inventory", "BoxBatch").objects.create(
            request_id=uuid.uuid4(), request_digest="old", actor=actor
        )
        old.get_model("inventory", "BoxBatchMember").objects.create(
            batch=batch, box=custom, position=0
        )

        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(Container.objects.count(), 3)
        a = Container.objects.get(pk=alice.pk)
        self.assertEqual(
            (a.code, a.name, a.random_name, a.title, a.location, a.description),
            ("B042", "Alice", "Alice", "", place, "Free-form description"),
        )
        box = Container.objects.get(pk=custom.pk)
        self.assertEqual(
            (box.code, box.name, box.random_name, box.title, box.designation),
            (custom.code, "Glass\nornaments", "Nigel", "Glass ornaments", "moving"),
        )
        self.assertEqual(
            (
                box.current_room,
                box.future_room,
                box.future_room_override,
                box.follows_current_room,
            ),
            ("", "Home office", "Home office", False),
        )
        self.assertEqual(a.current_room, "")
        self.assertEqual(a.future_room, "")
        self.assertTrue(a.follows_current_room)
        self.assertEqual(box.item_set.get().pk, item.pk)
        self.assertEqual(box.boxbatchmember_set.get().batch_id, batch.pk)
        self.assertEqual(
            (box.tag_set.get().pk, box.tag_set.get().encoding), (tag.pk, "verified")
        )
        self.assertEqual(Event.objects.get(pk=event.pk).after, {"name": "Nigel"})
        self.assertIn(Container.objects.get(pk=unnamed.pk).random_name, NAMES)
        from .box_allocation import next_number
        from .models import BoxCode

        self.assertTrue(BoxCode.objects.filter(code=custom.code).exists())
        self.assertEqual(next_number(), 43)
