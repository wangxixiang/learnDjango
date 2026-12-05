from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import IntegrityError, transaction
from django.test import TestCase

from hello.models import (
    RoleNameReservation,
    UserProfile,
    WMSInstallationState,
    WMSRole,
    Warehouse,
)


class WMSFoundationModelTests(TestCase):
    def test_existing_users_can_have_a_pending_profile_without_inferred_identity(self):
        User = get_user_model()
        user = User.objects.create_user(username="legacy", password="not-a-real-password")
        profile = UserProfile.objects.get(user=user)

        self.assertEqual(profile.user_type, UserProfile.UserType.PENDING)
        self.assertIsNone(profile.full_name)
        self.assertEqual(profile.phone, "")
        self.assertEqual(profile.version, 1)
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_super_admin_profile_is_unique_but_other_types_are_not(self):
        User = get_user_model()
        first = User.objects.create_user(username="first")
        second = User.objects.create_user(username="second")
        first_profile = UserProfile.objects.get(user=first)
        first_profile.user_type = UserProfile.UserType.SUPER_ADMIN
        first_profile.save(update_fields=["user_type"])

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UserProfile.objects.filter(user=second).update(user_type=UserProfile.UserType.SUPER_ADMIN)
        self.assertEqual(UserProfile.objects.filter(user_type="PENDING").count(), 1)

    def test_roles_wrap_groups_and_keep_group_membership_separate(self):
        User = get_user_model()
        user = User.objects.create_user(username="employee")
        group = Group.objects.create(name="Warehouse Operators")
        user.groups.add(group)
        role = WMSRole.objects.create(
            group=group,
            role_type=WMSRole.RoleType.BUSINESS,
            description="Operations",
        )

        self.assertEqual(role.group_id, group.pk)
        self.assertTrue(user.groups.filter(pk=group.pk).exists())
        self.assertEqual(role.version, 1)

    def test_role_name_reservation_is_globally_unique(self):
        first_group = Group.objects.create(name="First")
        second_group = Group.objects.create(name="Second")
        first_role = WMSRole.objects.create(group=first_group, role_type=WMSRole.RoleType.BUSINESS)
        second_role = WMSRole.objects.create(group=second_group, role_type=WMSRole.RoleType.BUSINESS)
        RoleNameReservation.objects.create(role=first_role, name="Old Name")

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                RoleNameReservation.objects.create(role=second_role, name="Old Name")

    def test_installation_state_defaults_to_uninitialized_and_is_singleton(self):
        state = WMSInstallationState.objects.get(singleton=1)
        self.assertFalse(state.initialized)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                WMSInstallationState.objects.create()

    def test_existing_warehouse_version_defaults_to_one(self):
        warehouse = Warehouse.objects.create(name="Existing",code="EXISTING",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Existing 1")
        self.assertEqual(warehouse.version, 1)
