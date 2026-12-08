from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, connection, transaction
from django.contrib import admin
from hello.admin import ReadOnlyDiagnosticsAdmin
from django.test import RequestFactory
from django.test import TestCase, Client
from unittest.mock import patch
from django.urls import reverse
from hello.models import (OperationLog, UserProfile, Warehouse, WMSInstallationState, WMSPermissionAnchor, WMSRole)
from hello.services.optimistic_lock import compare_and_swap
from hello.services.operation_log import create_operation_log
from hello.services.wms_permissions import has_wms_permission
from hello.tests.management_utils import grant_wms_access
from hello.models import InboundOrder, InboundStatus, Customer
from django.db.models import F

User=get_user_model()

class ManagementFeaturesTests(TestCase):
    def setUp(self):
        self.admin=User.objects.create_user(username="root",password="ValidPass12345!",is_staff=True,is_superuser=True)
        self.admin.wms_profile.user_type=UserProfile.UserType.SUPER_ADMIN
        self.admin.wms_profile.save(update_fields=["user_type"])
        WMSInstallationState.objects.update_or_create(singleton=1,defaults={"initialized":True})
        self.warehouse=Warehouse.objects.create(name="Main",code="MAIN-1",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Main 1",is_active=True)
        self.admin.wms_profile.last_warehouse=self.warehouse
        self.admin.wms_profile.save(update_fields=["last_warehouse"])
        self.client.force_login(self.admin)

    def test_user_management_pages_are_available_to_canonical_super_admin(self):
        self.assertEqual(self.client.get(reverse("user_list")).status_code,200)
        self.assertEqual(self.client.get(reverse("role_list")).status_code,200)
        self.assertEqual(self.client.get(reverse("warehouse_list")).status_code,200)

    def test_direct_user_permission_is_not_wms_grant(self):
        user=User.objects.create_user(username="plain",password="ValidPass12345!")
        ct=ContentType.objects.get_for_model(WMSPermissionAnchor)
        user.user_permissions.add(Permission.objects.get(content_type=ct,codename="view_inbound_orders"))
        self.assertFalse(has_wms_permission(user,"view_inbound_orders"))

    def test_role_permissions_are_combined_from_active_roles(self):
        user=User.objects.create_user(username="worker",password="ValidPass12345!")
        user.wms_profile.user_type=UserProfile.UserType.NORMAL_USER; user.wms_profile.save(update_fields=["user_type"])
        ct=ContentType.objects.get_for_model(WMSPermissionAnchor)
        view=Permission.objects.get(content_type=ct,codename="view_inbound_orders")
        create=Permission.objects.get(content_type=ct,codename="create_inbound_orders")
        for name,perm in (("role-a",view),("role-b",create)):
            group=Group.objects.create(name=name); WMSRole.objects.create(group=group,role_type=WMSRole.RoleType.BUSINESS); group.permissions.add(perm); user.groups.add(group)
        self.assertTrue(has_wms_permission(user,"view_inbound_orders"))
        self.assertTrue(has_wms_permission(user,"create_inbound_orders"))
        role_b=Group.objects.get(name="role-b").wms_role
        role_b.is_active=False; role_b.save(update_fields=["is_active"])
        self.assertFalse(has_wms_permission(user,"create_inbound_orders"))

    def test_unimplemented_permissions_are_always_denied(self):
        self.assertFalse(has_wms_permission(self.admin,"move_inventory"))
        self.assertFalse(has_wms_permission(self.admin,"not_in_catalog"))

    def test_user_creation_displays_temporary_password_once_and_audits_without_it(self):
        response=self.client.post(reverse("user_create"),{"username":"new-worker","email":"new@example.test","full_name":"New Worker","phone":"","user_type":"NORMAL_USER"})
        self.assertEqual(response.status_code,200)
        password=response.context["temporary_password"]
        self.assertTrue(password)
        self.assertTrue(User.objects.get(username="new-worker").wms_profile.must_change_password)
        log=OperationLog.objects.get(operation_type="USER_CREATE")
        self.assertNotIn(password,str(log.before_state)+str(log.after_state)+str(log.details))
        self.assertNotContains(self.client.get(reverse("user_list")),password)

    def test_user_edit_ignores_forged_superuser_fields(self):
        user=User.objects.create_user(username="staff",password="ValidPass12345!")
        response=self.client.post(reverse("user_edit",args=[user.pk]),{"version":user.wms_profile.version,"email":"","full_name":"Staff","phone":"","user_type":"NORMAL_USER","is_superuser":"on","is_staff":"on","roles":[],"warehouses":[]})
        user.refresh_from_db()
        self.assertFalse(user.is_superuser); self.assertFalse(user.is_staff)
        self.assertIn(response.status_code,(200,302))

    def test_user_warehouse_audit_scope_is_before_after_union(self):
        target=User.objects.create_user(username="warehouse-audit-target",password="ValidPass12345!")
        target.wms_profile.user_type=UserProfile.UserType.NORMAL_USER
        target.wms_profile.warehouses.add(self.warehouse)
        target.wms_profile.save(update_fields=["user_type"])
        second=Warehouse.objects.create(name="Second",code="SECOND-1",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Second 1")
        response=self.client.post(reverse("user_edit",args=[target.pk]),{
            "version":target.wms_profile.version,"email":"","full_name":"Target","phone":"",
            "user_type":"NORMAL_USER","roles":[],"warehouses":[second.pk],
        })
        self.assertEqual(response.status_code,302)
        log=OperationLog.objects.get(operation_type="USER_WAREHOUSES",object_id=target.pk)
        self.assertEqual(set(log.scope.warehouse_links.values_list("warehouse_id",flat=True)),{self.warehouse.pk,second.pk})
        self.assertEqual(set(log.before_state["warehouse_ids"]),{self.warehouse.pk})
        self.assertEqual(set(log.after_state["warehouse_ids"]),{second.pk})

    def test_role_creation_enforces_view_dependency_and_preserves_name(self):
        response=self.client.post(reverse("role_create"),{"name":"Operators","description":"ops","role_type":"BUSINESS","permissions":["create_inbound_orders"]})
        self.assertEqual(response.status_code,302)
        role=WMSRole.objects.get(group__name="Operators")
        codes=set(role.group.permissions.values_list("codename",flat=True))
        self.assertIn("view_inbound_orders",codes); self.assertIn("create_inbound_orders",codes)
        role.group.name="Renamed"; role.group.save(update_fields=["name"])
        from hello.models import RoleNameReservation
        RoleNameReservation.objects.filter(role=role,is_current=True).update(is_current=False)
        RoleNameReservation.objects.create(role=role,name="Renamed",is_current=True)
        self.assertTrue(RoleNameReservation.objects.filter(name="Operators",role=role).exists())

    def test_role_cannot_be_deleted_through_wms_admin(self):
        group=Group.objects.create(name="ReadOnly")
        WMSRole.objects.create(group=group,role_type=WMSRole.RoleType.BUSINESS)
        response=self.client.post(reverse("role_edit",args=[group.wms_role.pk]),{"delete":"1"})
        self.assertEqual(response.status_code,200)
        self.assertTrue(WMSRole.objects.filter(pk=group.wms_role.pk).exists())

    def test_warehouse_code_is_reserved_and_edit_uses_version(self):
        response=self.client.post(reverse("warehouse_create"),{"code":"NEW-1","name":"New","warehouse_type":"OWNED","country":"DE","postal_code":"10115","city":"Berlin","street_address":"Street 1","contact_name":"","contact_phone":"","area":"1.25","notes":""})
        self.assertEqual(response.status_code,302)
        new=Warehouse.objects.get(code="NEW-1")
        self.assertEqual(str(new.area),"1.25")
        self.assertTrue(new.code_reservations.filter(code="NEW-1").exists())

    def test_warehouse_toggle_enforces_target_warehouse_authorization(self):
        other=Warehouse.objects.create(name="Private",code="PRIVATE-TOGGLE",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Private 1")
        worker=User.objects.create_user(username="warehouse-toggle-admin",password="ValidPass12345!")
        worker.wms_profile.user_type=UserProfile.UserType.SYSTEM_ADMIN
        worker.wms_profile.last_warehouse=self.warehouse
        worker.wms_profile.warehouses.add(self.warehouse)
        worker.wms_profile.save(update_fields=["user_type","last_warehouse"])
        client=Client(raise_request_exception=False); client.force_login(worker)
        original=(other.is_active,other.version)

        denied=client.post(reverse("warehouse_toggle",args=[other.pk]),{"version":other.version})
        self.assertEqual(denied.status_code,403)
        other.refresh_from_db()
        self.assertEqual((other.is_active,other.version),original)
        self.assertFalse(OperationLog.objects.filter(module="WAREHOUSE",object_id=other.pk,operation_type="WAREHOUSE_STATUS").exists())

        allowed=client.post(reverse("warehouse_toggle",args=[self.warehouse.pk]),{"version":self.warehouse.version})
        self.assertEqual(allowed.status_code,302)
        self.warehouse.refresh_from_db()
        self.assertFalse(self.warehouse.is_active)
        self.assertTrue(OperationLog.objects.filter(module="WAREHOUSE",object_id=self.warehouse.pk,operation_type="WAREHOUSE_STATUS").exists())

    def test_canonical_super_admin_can_toggle_another_warehouse(self):
        other=Warehouse.objects.create(name="Second",code="SECOND-TOGGLE",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Second 1")
        response=self.client.post(reverse("warehouse_toggle",args=[other.pk]),{"version":other.version})
        self.assertEqual(response.status_code,302)
        other.refresh_from_db()
        self.assertFalse(other.is_active)
        self.assertTrue(OperationLog.objects.filter(module="WAREHOUSE",object_id=other.pk,operation_type="WAREHOUSE_STATUS").exists())

    def test_stale_version_is_rejected_by_shared_compare_and_swap(self):
        with self.assertRaises(ValidationError):
            compare_and_swap(Warehouse,self.warehouse.pk,0,{"name":"stale"})
        self.warehouse.refresh_from_db(); self.assertEqual(self.warehouse.name,"Main")

    def test_operation_log_is_immutable_at_model_and_database_layers(self):
        log = create_operation_log(
            operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User", object_id=1,
            object_code="model-delete", description="original", scope_type="SYSTEM",
        )
        with self.assertRaises(ValueError):
            log.delete()
        self.assertTrue(OperationLog.objects.filter(pk=log.pk).exists())

        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT name, tbl_name, sql FROM sqlite_master "
                "WHERE type = 'trigger' AND name IN (%s, %s) ORDER BY name",
                ["hello_operationlog_no_delete", "hello_operationlog_no_update"],
            )
            trigger_rows = cursor.fetchall()

        triggers = {name: (table_name, sql) for name, table_name, sql in trigger_rows}
        self.assertEqual(
            set(triggers),
            {"hello_operationlog_no_update", "hello_operationlog_no_delete"},
        )
        for name, event in (
            ("hello_operationlog_no_update", "UPDATE"),
            ("hello_operationlog_no_delete", "DELETE"),
        ):
            table_name, sql = triggers[name]
            self.assertEqual(table_name, "hello_operationlog")
            normalized_sql = " ".join(sql.lower().replace('"', "").split())
            self.assertIn(f"before {event.lower()} on hello_operationlog", normalized_sql)
            self.assertIn("raise(abort, 'operationlog is append-only')", normalized_sql)

        operations = (
            ("queryset-update", lambda pk: OperationLog.objects.filter(pk=pk).update(description="changed")),
            ("queryset-delete", lambda pk: OperationLog.objects.filter(pk=pk).delete()),
            (
                "raw-update",
                lambda pk: self._execute_operationlog_sql(
                    "UPDATE hello_operationlog SET description = %s WHERE id = %s",
                    ["changed", pk],
                ),
            ),
            (
                "raw-delete",
                lambda pk: self._execute_operationlog_sql(
                    "DELETE FROM hello_operationlog WHERE id = %s", [pk]
                ),
            ),
        )
        for object_code, operation in operations:
            with self.subTest(operation=object_code):
                entry = create_operation_log(
                    operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User",
                    object_id=1, object_code=object_code, description="original",
                    scope_type="SYSTEM",
                )
                with self.assertRaises(DatabaseError):
                    with transaction.atomic():
                        operation(entry.pk)

                entry.refresh_from_db()
                self.assertEqual(entry.description, "original")
                self.assertEqual(entry.object_code, object_code)
                self.assertTrue(OperationLog.objects.filter(pk=entry.pk).exists())

    @staticmethod
    def _execute_operationlog_sql(sql, params):
        with connection.cursor() as cursor:
            cursor.execute(sql, params)


    def test_pending_user_gets_no_permission_even_with_legacy_group(self):
        user=User.objects.create_user(username="pending",password="ValidPass12345!")
        group=Group.objects.create(name="legacy-unwrapped")
        ct=ContentType.objects.get_for_model(WMSPermissionAnchor)
        group.permissions.add(Permission.objects.get(content_type=ct,codename="view_inbound_orders"))
        user.groups.add(group)
        self.assertFalse(has_wms_permission(user,"view_inbound_orders"))
        client=Client(); client.force_login(user)
        self.assertRedirects(client.get(reverse("inbound_list")),reverse("account_pending"),fetch_redirect_response=False)

    def test_cross_warehouse_order_id_is_hidden(self):
        worker=User.objects.create_user(username="scoped",password="ValidPass12345!")
        grant_wms_access(worker,self.warehouse,"view_inbound_orders")
        other=Warehouse.objects.create(name="Other",code="OTHER-1",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Other 1")
        order=InboundOrder.objects.create(code="OTHER-IN",warehouse=other,customer=Customer.objects.create(name="Other customer"),status=InboundStatus.DRAFT)
        client=Client(); client.force_login(worker)
        self.assertEqual(client.get(reverse("inbound_detail",args=[order.pk])).status_code,404)

    def test_inactive_authorized_warehouse_has_get_only_history(self):
        worker=User.objects.create_user(username="history",password="ValidPass12345!")
        grant_wms_access(worker,self.warehouse,"view_inbound_orders")
        old=Warehouse.objects.create(name="Closed",code="OLD-1",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Old 1",is_active=False)
        worker.wms_profile.warehouses.add(old)
        order=InboundOrder.objects.create(code="OLD-IN",warehouse=old,customer=Customer.objects.create(name="Old customer"),status=InboundStatus.RECEIVED)
        client=Client(); client.force_login(worker)
        response=client.get(reverse("historical_inbound"),{"warehouse_id":old.pk})
        self.assertEqual(response.status_code,200)
        self.assertContains(response,order.code)
        self.assertEqual(client.post(reverse("historical_inbound"),{"warehouse_id":old.pk}).status_code,403)
        self.assertEqual(client.get(reverse("historical_inbound_detail",args=[order.pk])).status_code,200)

    def test_unassigned_inactive_warehouse_history_is_hidden(self):
        worker=User.objects.create_user(username="no-history",password="ValidPass12345!")
        grant_wms_access(worker,self.warehouse,"view_inbound_orders")
        old=Warehouse.objects.create(name="Private",code="PRIVATE-1",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Private 1",is_active=False)
        order=InboundOrder.objects.create(code="PRIVATE-IN",warehouse=old,customer=Customer.objects.create(name="Private customer"),status=InboundStatus.RECEIVED)
        client=Client(); client.force_login(worker)
        self.assertEqual(client.get(reverse("historical_inbound_detail",args=[order.pk])).status_code,404)

    def test_no_current_warehouse_blocks_management(self):
        self.admin.wms_profile.last_warehouse=None; self.admin.wms_profile.save(update_fields=["last_warehouse"])
        client=Client(raise_request_exception=False); client.force_login(self.admin)
        self.assertEqual(client.get(reverse("user_list")).status_code,302)

    def test_audit_failure_rolls_back_user_creation(self):
        with patch("hello.services.management_audit.create_operation_log",side_effect=RuntimeError("audit unavailable")):
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("user_create"),{"username":"rollback-user","email":"","full_name":"Rollback","phone":"","user_type":"NORMAL_USER"})
        self.assertFalse(User.objects.filter(username="rollback-user").exists())

    def test_self_service_super_admin_password_change_preserves_login(self):
        response=self.client.post(reverse("superadmin_password_change"),{"current_password":"ValidPass12345!","new_password1":"AnotherValid123!","new_password2":"AnotherValid123!"})
        self.assertEqual(response.status_code,302)
        self.admin.refresh_from_db(); self.assertTrue(self.admin.check_password("AnotherValid123!"))
        self.assertTrue(self.client.get(reverse("profile")).wsgi_request.user.is_authenticated)
        self.assertTrue(OperationLog.objects.filter(operation_type="SUPER_ADMIN_PASSWORD_CHANGE").exists())


    def test_role_form_renders_dependency_preview_and_rename_reserves_old_name(self):
        self.assertContains(self.client.get(reverse("role_create")),"保存前权限预览")
        self.client.post(reverse("role_create"),{"name":"Picker","description":"","role_type":"BUSINESS","permissions":["view_inbound_orders"]})
        role=WMSRole.objects.get(group__name="Picker"); role_id=role.pk
        response=self.client.post(reverse("role_edit",args=[role.pk]),{"name":"Picker 2","description":"updated","role_type":"BUSINESS","permissions":["view_inbound_orders"],"version":role.version})
        self.assertEqual(response.status_code,302)
        role.refresh_from_db(); self.assertEqual(role.pk,role_id); self.assertEqual(role.group.name,"Picker 2")
        from hello.models import RoleNameReservation
        self.assertTrue(RoleNameReservation.objects.filter(role=role,name="Picker",is_current=False).exists())
        conflict=self.client.post(reverse("role_create"),{"name":"Picker","description":"","role_type":"BUSINESS","permissions":[]})
        self.assertEqual(conflict.status_code,200)
        self.assertContains(conflict,"已被当前或历史角色使用")


    def test_user_role_and_warehouse_stale_forms_are_rejected_with_refresh_message(self):
        target=User.objects.create_user(username="stale-target",password="ValidPass12345!")
        stale_profile_version=target.wms_profile.version
        from django.db.models import F
        UserProfile.objects.filter(pk=target.wms_profile.pk).update(version=F("version")+1)
        user_response=self.client.post(reverse("user_edit",args=[target.pk]),{"version":stale_profile_version,"email":"changed@example.test","full_name":"Changed","phone":"","user_type":"NORMAL_USER","roles":[],"warehouses":[]})
        self.assertEqual(user_response.status_code,200)
        self.assertContains(user_response,"记录已被其他用户修改")
        target.refresh_from_db(); self.assertEqual(target.email,"")

        group=Group.objects.create(name="Stale Role"); role=WMSRole.objects.create(group=group,role_type=WMSRole.RoleType.BUSINESS)
        RoleNameReservation=__import__("hello.models",fromlist=["RoleNameReservation"]).RoleNameReservation
        RoleNameReservation.objects.create(role=role,name=group.name,is_current=True)
        old_role_version=role.version; WMSRole.objects.filter(pk=role.pk).update(version=F("version")+1)
        role_response=self.client.post(reverse("role_edit",args=[role.pk]),{"version":old_role_version,"name":"Changed Role","description":"x","role_type":"BUSINESS","permissions":[]})
        self.assertEqual(role_response.status_code,200)
        self.assertContains(role_response,"记录已被其他用户修改")
        group.refresh_from_db(); self.assertEqual(group.name,"Stale Role")

        old_warehouse_version=self.warehouse.version; Warehouse.objects.filter(pk=self.warehouse.pk).update(version=F("version")+1)
        warehouse_response=self.client.post(reverse("warehouse_edit",args=[self.warehouse.pk]),{"version":old_warehouse_version,"code":"MAIN-1","name":"Changed Main","warehouse_type":"OWNED","country":"DE","postal_code":"10115","city":"Berlin","street_address":"Main 1","contact_name":"","contact_phone":"","area":"","notes":""})
        self.assertEqual(warehouse_response.status_code,200)
        self.assertContains(warehouse_response,"记录已被其他用户修改")
        self.warehouse.refresh_from_db(); self.assertEqual(self.warehouse.name,"Main")

    def test_admin_is_read_only_even_for_canonical_super_admin(self):
        response=self.client.get("/admin/")
        self.assertEqual(response.status_code,200)
        model_admin=ReadOnlyDiagnosticsAdmin(Warehouse, admin.site)
        request=RequestFactory().get("/admin/"); request.user=self.admin
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
