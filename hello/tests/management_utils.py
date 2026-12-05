from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from hello.models import WMSPermissionAnchor, WMSRole, UserProfile, WMSInstallationState


def grant_wms_access(user, warehouse, *codenames):
    WMSInstallationState.objects.update_or_create(singleton=1,defaults={"initialized":True})
    profile=user.wms_profile
    profile.user_type=UserProfile.UserType.NORMAL_USER
    profile.last_warehouse=warehouse
    profile.save(update_fields=["user_type","last_warehouse"])
    profile.warehouses.add(warehouse)
    group,_=Group.objects.get_or_create(name="test-inbound-inventory-role")
    role,_=WMSRole.objects.get_or_create(group=group,defaults={"role_type":WMSRole.RoleType.BUSINESS})
    content_type=ContentType.objects.get_for_model(WMSPermissionAnchor)
    group.permissions.add(*Permission.objects.filter(content_type=content_type,codename__in=codenames))
    user.groups.add(group)
