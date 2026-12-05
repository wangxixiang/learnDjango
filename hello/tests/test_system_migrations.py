import importlib

from django.test import SimpleTestCase, override_settings


migration = importlib.import_module(
    "hello.migrations.0004_wmsinstallationstate_warehouse_version_wmsrole_and_more"
)


class FakeRelatedManager:
    def __init__(self, values):
        self.values = values

    def values_list(self, *fields, **kwargs):
        return list(self.values)


class FakeGroup:
    def __init__(self, name, pk, user_ids=(), permission_ids=()):
        self.name = name
        self.pk = pk
        self.user_set = FakeRelatedManager(user_ids)
        self.permissions = FakeRelatedManager(permission_ids)


class FakeGroupQuery:
    def __init__(self, groups):
        self.groups = groups

    def order_by(self, *fields):
        return self

    def values_list(self, *fields):
        return [(group.name, group.pk) for group in self.groups]


class FakeGroupManager:
    def __init__(self, groups):
        self.groups = groups

    def filter(self, **kwargs):
        allowed_names = kwargs["name__in"]
        return FakeGroupQuery([g for g in self.groups if g.name in allowed_names])

    def get(self, pk):
        return next(g for g in self.groups if g.pk == pk)

    def create(self, name):
        group = FakeGroup(name, max([g.pk for g in self.groups], default=0) + 1)
        self.groups.append(group)
        return group


class FakeApps:
    def __init__(self, groups):
        self.groups = groups

    def get_model(self, app_label, model_name):
        if (app_label, model_name) != ("auth", "Group"):
            raise LookupError((app_label, model_name))
        return type("Group", (), {"objects": FakeGroupManager(self.groups)})


class FakeQuery:
    def __init__(self, values):
        self.values = values

    def values_list(self, *fields, **kwargs):
        return list(self.values)


class FakeUserManager:
    def order_by(self, *fields):
        return FakeQuery([8, 12])


class FakeProfileManager:
    def __init__(self):
        self.created = []

    def bulk_create(self, rows):
        self.created.extend(rows)


class FakeModel:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class FakeCreateManager:
    def __init__(self):
        self.created = []

    def create(self, **kwargs):
        item = FakeModel(pk=len(self.created) + 1, **kwargs)
        self.created.append(item)
        return item


class FakeInstallationManager:
    def get_or_create(self, **kwargs):
        return FakeModel(**kwargs), True


class FakeSeedApps:
    def __init__(self):
        self.groups = []
        self.profiles = FakeProfileManager()
        self.roles = FakeCreateManager()
        self.reservations = FakeCreateManager()
        self.installations = FakeInstallationManager()

    def get_model(self, app_label, model_name=None):
        if model_name is None:
            app_label, model_name = app_label.split(".", 1)
        models = {
            ("auth", "User"): type("User", (), {"objects": FakeUserManager()}),
            ("auth", "Group"): type("Group", (), {"objects": FakeGroupManager(self.groups)}),
            ("hello", "UserProfile"): type("UserProfile", (), {"objects": self.profiles, "__init__": FakeModel.__init__}),
            ("hello", "WMSRole"): type("WMSRole", (), {"objects": self.roles, "__init__": FakeModel.__init__}),
            ("hello", "RoleNameReservation"): type("RoleNameReservation", (), {"objects": self.reservations, "__init__": FakeModel.__init__}),
            ("hello", "WMSInstallationState"): type("WMSInstallationState", (), {"objects": self.installations, "__init__": FakeModel.__init__}),
        }
        return models[(app_label, model_name)]


class WMSFoundationMigrationTests(SimpleTestCase):
    def test_group_name_preflight_reports_conflicts_without_mutating_them(self):
        original = [FakeGroup("Super Admin", 17), FakeGroup("Historical", 21)]
        with self.assertRaisesRegex(RuntimeError, r"Super Admin.*id=17"):
            migration.preflight_preset_group_names(FakeApps(original), None)
        self.assertEqual([(g.name, g.pk) for g in original], [
            ("Super Admin", 17),
            ("Historical", 21),
        ])

    def test_group_name_preflight_allows_a_clear_namespace(self):
        migration.preflight_preset_group_names(FakeApps([FakeGroup("Historical", 21)]), None)

    @override_settings(WMS_PRESET_GROUP_MAPPING={
        "Super Admin": {
            "group_id": 17,
            "confirmed_user_ids": [4],
            "confirmed_permission_ids": [9],
        }
    })
    def test_explicit_mapping_requires_exact_confirmed_members_and_permissions(self):
        group = FakeGroup("Super Admin", 17, [4], [9])
        migration.preflight_preset_group_names(FakeApps([group]), None)
        group.user_set.values = [4, 5]
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            migration.preflight_preset_group_names(FakeApps([group]), None)

    @override_settings(WMS_PRESET_GROUP_MAPPING={})
    def test_backfill_marks_every_legacy_account_pending_without_assigning_roles(self):
        apps = FakeSeedApps()
        migration.seed_wms_foundation(apps, None)

        self.assertEqual(
            [(profile.user_id, profile.user_type) for profile in apps.profiles.created],
            [(8, "PENDING"), (12, "PENDING")],
        )
        self.assertEqual(len(apps.groups), 2)
        self.assertTrue(all(not group.user_set.values and not group.permissions.values for group in apps.groups))
        self.assertEqual([role.role_type for role in apps.roles.created], [
            "SYSTEM_PRESET",
            "SYSTEM_PRESET",
        ])

    def test_migration_preflight_runs_before_any_schema_write(self):
        operations = migration.Migration.operations
        self.assertEqual(operations[0].__class__.__name__, "RunPython")
        self.assertEqual(operations[0].code, migration.preflight_preset_group_names)
