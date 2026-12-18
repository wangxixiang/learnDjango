import json

from django import forms

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Sum, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.contrib import messages
from django.core.paginator import Paginator
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from hello.forms import ForcedPasswordChangeForm
from hello.management_forms import UserCreateForm, UserEditForm, RoleForm, WarehouseForm, SuperAdminPasswordForm
from hello.models import (UserProfile, WMSRole, RoleNameReservation, Warehouse, WarehouseCodeReservation,
                          WMSInstallationState, WMSPermissionAnchor, InboundOrder, Inventory, InventoryStatus, OperationLog)
from hello.permission_catalog import CATALOG
from hello.services.account_security import reset_user_password, set_account_active, lock_profile, unlock_profile, AUTH_VERSION_SESSION_KEY
from hello.services.management_audit import create_management_audit
from hello.services.operation_log import visible_operation_logs
from hello.services.optimistic_lock import compare_and_swap
from hello.services.wms_permissions import require_wms_permission, canonical_super_admin
from hello.services.warehouse_access import accessible_warehouses, assign_user_warehouses, require_current_warehouse

User=get_user_model()

OPERATION_LOG_MODULE_LABELS = {
    "USER": "用户",
    "ROLE": "角色",
    "WAREHOUSE": "仓库",
    "INBOUND": "入库",
    "INVENTORY": "库存",
    "OUTBOUND": "出库",
}
OPERATION_LOG_TYPE_LABELS = {
    "USER_CREATE": "创建用户",
    "USER_UPDATE": "更新用户/资料",
    "USER_ACCOUNT_UPDATE": "编辑用户账号",
    "USER_PROFILE_UPDATE": "更新个人资料",
    "USER_STATUS": "启用/禁用用户",
    "USER_LOCK": "锁定用户",
    "USER_UNLOCK": "解锁用户",
    "USER_PASSWORD_RESET": "重置密码",
    "USER_ROLES": "修改用户角色",
    "USER_WAREHOUSES": "修改仓库授权",
    "ROLE_CREATE": "创建角色",
    "ROLE_UPDATE": "编辑角色",
    "ROLE_STATUS": "启用/停用角色",
    "ROLE_PERMISSIONS": "修改角色权限",
    "WAREHOUSE_CREATE": "创建仓库",
    "WAREHOUSE_UPDATE": "编辑仓库",
    "WAREHOUSE_STATUS": "启用/停用仓库",
    "WAREHOUSE_CODE": "修改仓库编号",
    "SUPER_ADMIN_PASSWORD_CHANGE": "修改超级管理员密码",
    "INBOUND_RECEIVE": "入库收货",
    "LOCATION_LOCK": "锁定库位",
    "LOCATION_UNLOCK": "解锁库位",
    "LOCATION_UNLOCK_ALL": "批量解锁库位",
    "CARTON_LABEL_CONFIRM": "确认贴箱标",
    "CARTON_LABEL_UNDO": "撤销贴箱标",
}

def _gate(request, code):
    require_wms_permission(request.user, code)
    state=WMSInstallationState.objects.filter(pk=1,initialized=True).exists()
    if not state: raise PermissionDenied
    if not getattr(request,"current_warehouse",None) and request.resolver_match.url_name not in {"warehouse_bootstrap","warehouse_select"}:
        raise PermissionDenied("请先选择当前工作仓库。")

def _page(request, qs, template, context):
    page_size=int(request.GET.get("page_size",20)) if request.GET.get("page_size","").isdigit() else 20
    if page_size not in (20,50,100): page_size=20
    page=Paginator(qs, page_size).get_page(request.GET.get("page"))
    query=request.GET.copy(); query.pop("page",None); query["page_size"]=str(page_size)
    return render(request,template,{**context,"page_obj":page,"page_size":page_size,"filter_query":query.urlencode()})


def operation_log_list(request):
    _gate(request, "view_operation_logs")

    visible_logs = visible_operation_logs(request.user)
    logs = visible_logs.select_related(
        "operator", "operator__wms_profile", "created_by", "created_by__wms_profile"
    ).order_by("-created_at", "-pk")
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    module = request.GET.get("module", "").strip()
    operation_type = request.GET.get("operation_type", "").strip()
    operator = request.GET.get("operator", "").strip()
    q = request.GET.get("q", "").strip()

    try:
        parsed_date_from = parse_date(date_from) if date_from else None
    except ValueError:
        parsed_date_from = None
    try:
        parsed_date_to = parse_date(date_to) if date_to else None
    except ValueError:
        parsed_date_to = None

    if parsed_date_from:
        logs = logs.filter(created_at__date__gte=parsed_date_from)
    if parsed_date_to:
        logs = logs.filter(created_at__date__lte=parsed_date_to)
    if module:
        logs = logs.filter(module=module)
    if operation_type:
        logs = logs.filter(operation_type=operation_type)
    if operator:
        logs = logs.filter(
            Q(operator__username__icontains=operator)
            | Q(operator__wms_profile__full_name__icontains=operator)
        )
    if q:
        logs = logs.filter(
            Q(object_code__icontains=q)
            | Q(object_type__icontains=q)
            | Q(description__icontains=q)
        )

    page_size = int(request.GET.get("page_size", 20)) if request.GET.get("page_size", "").isdigit() else 20
    if page_size not in (20, 50, 100):
        page_size = 20
    paginator = Paginator(logs, page_size)
    page_obj = paginator.get_page(request.GET.get("page"))
    for log in page_obj:
        log.actor = log.operator or log.created_by
        log.module_label = OPERATION_LOG_MODULE_LABELS.get(log.module, log.module)
        log.operation_label = OPERATION_LOG_TYPE_LABELS.get(log.operation_type, log.operation_type)
        log.details_json = json.dumps(log.details, ensure_ascii=False, indent=2, sort_keys=True)
        log.before_json = json.dumps(log.before_state, ensure_ascii=False, indent=2, sort_keys=True)
        log.after_json = json.dumps(log.after_state, ensure_ascii=False, indent=2, sort_keys=True)

    query = request.GET.copy()
    query.pop("page", None)
    query["page_size"] = str(page_size)
    module_values = visible_logs.order_by().values_list("module", flat=True).distinct()
    module_options = [
        {"value": value, "label": OPERATION_LOG_MODULE_LABELS.get(value, value)}
        for value in module_values if value
    ]
    operation_type_values = visible_logs.order_by().values_list(
        "operation_type", flat=True
    ).distinct()
    type_options = [
        {"value": value, "label": OPERATION_LOG_TYPE_LABELS.get(value, value)}
        for value in operation_type_values if value
    ]
    return render(request, "hello/operation_log_list.html", {
        "page_obj": page_obj,
        "paginator": paginator,
        "filter_query": query.urlencode(),
        "page_size": page_size,
        "page_size_choices": (20, 50, 100),
        "date_from": date_from if parsed_date_from else "",
        "date_to": date_to if parsed_date_to else "",
        "module": module,
        "operation_type": operation_type,
        "operator": operator,
        "q": q,
        "module_options": module_options,
        "type_options": type_options,
    })

def user_list(request):
    _gate(request,"manage_users")
    qs=User.objects.select_related("wms_profile").prefetch_related("groups","wms_profile__warehouses").order_by("username")
    q=request.GET.get("q","").strip(); status=request.GET.get("status",""); lock_status=request.GET.get("lock_status",""); kind=request.GET.get("user_type","")
    if not canonical_super_admin(request.user):
        qs=qs.filter(wms_profile__user_type__in=[UserProfile.UserType.NORMAL_USER,UserProfile.UserType.PENDING]).filter(
            Q(wms_profile__user_type=UserProfile.UserType.PENDING) | Q(wms_profile__warehouses__in=request.user.wms_profile.warehouses.values("pk"))
        ).distinct()
    if q: qs=qs.filter(username__icontains=q) | qs.filter(email__icontains=q) | qs.filter(wms_profile__full_name__icontains=q)
    if status=="active": qs=qs.filter(is_active=True)
    elif status=="disabled": qs=qs.filter(is_active=False)
    locked=Q(wms_profile__is_manually_locked=True) | Q(wms_profile__locked_until__gt=timezone.now())
    if lock_status=="locked": qs=qs.filter(locked)
    elif lock_status=="unlocked": qs=qs.exclude(locked)
    if kind: qs=qs.filter(wms_profile__user_type=kind)
    return _page(request,qs,"hello/user_list.html",{"q":q,"status":status,"lock_status":lock_status,"user_type":kind,"user_type_choices":UserProfile.UserType.choices,"now":timezone.now()})

def user_create(request):
    _gate(request,"manage_users")
    form=UserCreateForm(request.POST or None,actor=request.user)
    temp=None
    if request.method=="POST" and form.is_valid():
        d=form.cleaned_data
        with transaction.atomic():
            require_current_warehouse(request,write=True)
            user=User.objects.create_user(username=d["username"],email=d["email"],password=None,is_staff=False,is_superuser=False)
            profile=user.wms_profile; profile.user_type=d["user_type"]; profile.full_name=d["full_name"]; profile.phone=d["phone"]; profile.save()
            assign_user_warehouses(request.user,user,d["warehouses"])
            user.groups.add(*[r.group for r in d["roles"]])
            temp=reset_user_password(user)
            create_management_audit(operation_type="USER_CREATE",module="USER",object_type="User",object_id=user.pk,object_code=user.username,description="创建用户",operator=request.user,after={"username":user.username,"email":user.email,"user_type":profile.user_type,"roles":list(d["roles"].values_list("group__name",flat=True))})
            created_warehouse_ids = list(d["warehouses"].values_list("pk", flat=True))
            if created_warehouse_ids:
                create_management_audit(operation_type="USER_WAREHOUSES",module="USER",object_type="User",object_id=user.pk,object_code=user.username,description="初始仓库授权",operator=request.user,before={"warehouse_ids":[]},after={"warehouse_ids":created_warehouse_ids},warehouse_ids=created_warehouse_ids)
        return render(request,"hello/user_created.html",{"user":user,"temporary_password":temp})
    return render(request,"hello/management_form.html",{"title":"创建用户","form":form})

def _user_manageable(actor,target):
    ap=actor.wms_profile; tp=target.wms_profile
    if tp.user_type==UserProfile.UserType.SUPER_ADMIN or actor.pk==target.pk: return False
    if ap.user_type!=UserProfile.UserType.SUPER_ADMIN and tp.user_type!=UserProfile.UserType.NORMAL_USER: return False
    if ap.user_type!=UserProfile.UserType.SUPER_ADMIN and tp.user_type != UserProfile.UserType.PENDING and not tp.warehouses.filter(pk__in=ap.warehouses.values("pk")).exists(): return False
    return True

def user_edit(request, user_id):
    _gate(request,"manage_users"); target=get_object_or_404(User.objects.select_related("wms_profile"),pk=user_id)
    if not _user_manageable(request.user,target): raise PermissionDenied
    p=target.wms_profile
    initial={"email":target.email,"full_name":p.full_name or "","phone":p.phone,"user_type":p.user_type,"roles":target.groups.filter(wms_role__isnull=False).values_list("wms_role",flat=True),"warehouses":p.warehouses.values_list("pk",flat=True),"version":p.version}
    form=UserEditForm(request.POST or None,initial=initial,actor=request.user,target=target)
    if request.method=="POST" and form.is_valid():
        d=form.cleaned_data
        with transaction.atomic():
            require_current_warehouse(request,write=True)
            before_warehouse_ids = set(p.warehouses.values_list("pk", flat=True))
            before={"email":target.email,"full_name":p.full_name,"phone":p.phone,"user_type":p.user_type,"roles":list(target.groups.values_list("name",flat=True))}
            try:
                compare_and_swap(UserProfile,p.pk,d["version"],{"full_name":d["full_name"],"phone":d["phone"],"user_type":d["user_type"]},{"user_type":p.user_type})
            except ValidationError as exc:
                form.add_error(None,exc)
                return render(request,"hello/management_form.html",{"title":f"编辑用户：{target.username}","form":form})
            target.email=d["email"]; target.save(update_fields=["email"])
            p.refresh_from_db(); assign_user_warehouses(request.user,target,d["warehouses"]); target.groups.filter(wms_role__isnull=False).exclude(wms_role__in=d["roles"]).delete(); target.groups.add(*[r.group for r in d["roles"]])
            after={"email":target.email,"full_name":p.full_name,"phone":p.phone,"user_type":p.user_type,"roles":list(target.groups.values_list("name",flat=True))}
            create_management_audit(operation_type="USER_ACCOUNT_UPDATE",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="编辑用户",operator=request.user,before=before,after=after)
            if before["roles"] != after["roles"]:
                create_management_audit(operation_type="USER_ROLES",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="修改用户角色",operator=request.user,before={"roles":before["roles"]},after={"roles":after["roles"]})
            after_warehouse_ids = set(p.warehouses.values_list("pk", flat=True))
            if before_warehouse_ids != after_warehouse_ids:
                create_management_audit(operation_type="USER_WAREHOUSES",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="修改用户仓库授权",operator=request.user,before={"warehouse_ids":sorted(before_warehouse_ids)},after={"warehouse_ids":sorted(after_warehouse_ids)},warehouse_ids=before_warehouse_ids | after_warehouse_ids)
        messages.success(request,"用户已更新。"); return redirect("user_list")
    return render(request,"hello/management_form.html",{"title":f"编辑用户：{target.username}","form":form})

def user_toggle(request,user_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_users"); target=get_object_or_404(User.objects.select_related("wms_profile"),pk=user_id)
    if not _user_manageable(request.user,target): raise PermissionDenied
    reason=request.POST.get("reason","").strip()
    if not reason: raise ValidationError("启用或禁用必须填写原因。")
    before={"is_active":target.is_active}
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        try:
            set_account_active(target,not target.is_active,actor=request.user,expected_version=int(request.POST.get("version",-1)))
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("user_list")
        create_management_audit(operation_type="USER_STATUS",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="启用/禁用用户",operator=request.user,before=before,after={"is_active":not before["is_active"],"reason":reason})
    return redirect("user_list")

def user_reset_password(request,user_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_users"); target=get_object_or_404(User.objects.select_related("wms_profile"),pk=user_id)
    if not _user_manageable(request.user,target): raise PermissionDenied
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        before={"must_change_password":target.wms_profile.must_change_password,"is_active":target.is_active}
        try:
            password=reset_user_password(target,expected_version=int(request.POST.get("version",-1)))
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("user_list")
        create_management_audit(operation_type="USER_PASSWORD_RESET",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="重置用户密码",operator=request.user,before=before,after={"must_change_password":True,"is_active":target.is_active})
    return render(request,"hello/user_created.html",{"user":target,"temporary_password":password})

def user_lock(request,user_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_users"); target=get_object_or_404(User.objects.select_related("wms_profile"),pk=user_id)
    if not _user_manageable(request.user,target): raise PermissionDenied
    reason=request.POST.get("reason","").strip()
    before={"is_manually_locked":target.wms_profile.is_manually_locked,"locked_until":target.wms_profile.locked_until,"failed_login_count":target.wms_profile.failed_login_count}
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        try:
            lock_profile(target.wms_profile,reason,actor=request.user,expected_version=int(request.POST.get("version",-1)))
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("user_list")
        create_management_audit(operation_type="USER_LOCK",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="手动锁定用户",operator=request.user,before=before,after={"is_manually_locked":True,"reason":reason})
    return redirect("user_list")

def user_unlock(request,user_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_users"); target=get_object_or_404(User.objects.select_related("wms_profile"),pk=user_id)
    if not _user_manageable(request.user,target): raise PermissionDenied
    before={"is_manually_locked":target.wms_profile.is_manually_locked,"locked_until":target.wms_profile.locked_until,"failed_login_count":target.wms_profile.failed_login_count}
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        try:
            unlock_profile(target.wms_profile,expected_version=int(request.POST.get("version",-1)))
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("user_list")
        create_management_audit(operation_type="USER_UNLOCK",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="解除用户锁定",operator=request.user,before=before,after={"is_manually_locked":False,"locked_until":None,"failed_login_count":0})
    return redirect("user_list")

class ProfileDetailsForm(forms.Form):
    full_name = forms.CharField(label="姓名", max_length=150, required=False)
    phone = forms.CharField(label="电话", max_length=30, required=False)
    email = forms.EmailField(label="邮箱", max_length=254, required=False)
    version = forms.IntegerField(min_value=0)


def _profile_json(request):
    return request.headers.get("Accept") == "application/json"


def _profile_fields(user, profile, requires_password):
    return {
        "full_name": profile.full_name or "",
        "phone": profile.phone,
        "email": user.email,
        "version": profile.version,
        "requires_password": requires_password,
    }


def _profile_error(request, message, status):
    if _profile_json(request):
        return JsonResponse({"message": message}, status=status)
    messages.error(request, message)
    return redirect("profile")


@never_cache
@require_http_methods(["GET", "POST"])
def profile(request):
    user = request.user
    p = user.wms_profile
    requires_password = canonical_super_admin(user)
    if request.method == "GET":
        if _profile_json(request):
            return JsonResponse(_profile_fields(user, p, requires_password))
        return redirect(reverse("home") + "?profile=1")

    form = ProfileDetailsForm(request.POST)
    if not form.is_valid():
        return _profile_error(request, " ".join(
            f"{form.fields[key].label or key}：{' '.join(errors)}" for key, errors in form.errors.items()
        ), 400)
    if requires_password and not user.check_password(request.POST.get("current_password", "")):
        return _profile_error(request, "当前密码不正确。", 403)

    fields = form.cleaned_data
    before = {"full_name": p.full_name, "phone": p.phone, "email": user.email}
    with transaction.atomic():
        try:
            compare_and_swap(UserProfile, p.pk, fields["version"], {
                "full_name": fields["full_name"], "phone": fields["phone"],
            })
        except ValidationError as exc:
            return _profile_error(request, " ".join(exc.messages), 409)
        user.email = fields["email"]
        user.save(update_fields=["email"])
        p.refresh_from_db()
        create_management_audit(
            operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User",
            object_id=user.pk, object_code=user.username, description="更新个人资料",
            operator=user, before=before,
            after={"full_name": p.full_name, "phone": p.phone, "email": user.email},
        )
    message = "个人资料已更新。"
    if _profile_json(request):
        return JsonResponse({"message": message, "profile": _profile_fields(user, p, requires_password)})
    messages.success(request, message)
    return redirect("profile")

def role_list(request):
    _gate(request,"manage_roles"); qs=WMSRole.objects.select_related("group").order_by("group__name")
    q=request.GET.get("q",""); kind=request.GET.get("type",""); status=request.GET.get("status","")
    if q: qs=qs.filter(group__name__icontains=q)
    if kind: qs=qs.filter(role_type=kind)
    if status in ("true","false"): qs=qs.filter(is_active=(status=="true"))
    return _page(request,qs,"hello/role_list.html",{"q":q,"type":kind,"status":status})

def role_edit(request,role_id=None):
    _gate(request,"manage_roles"); role=get_object_or_404(WMSRole.objects.select_related("group"),pk=role_id) if role_id else None
    if role and role.role_type==WMSRole.RoleType.SYSTEM_PRESET: raise PermissionDenied
    initial={"name":role.group.name,"description":role.description,"role_type":role.role_type,"permissions":list(role.group.permissions.filter(content_type__model="wmspermissionanchor").values_list("codename",flat=True)),"version":role.version} if role else None
    form=RoleForm(request.POST or None,initial=initial,actor=request.user,role=role)
    if request.method=="POST" and form.is_valid():
        d=form.cleaned_data
        with transaction.atomic():
            require_current_warehouse(request,write=True)
            if role:
                before={"name":role.group.name,"description":role.description,"role_type":role.role_type,"is_active":role.is_active,"permissions":sorted(initial["permissions"])}
                try:
                    compare_and_swap(WMSRole,role.pk,d["version"],{"description":d["description"],"role_type":d["role_type"]},{"is_active":role.is_active})
                except ValidationError as exc:
                    form.add_error(None,exc)
                    return render(request,"hello/management_form.html",{"title":"编辑角色","form":form,"permission_catalog":CATALOG,"selected_permissions":form["permissions"].value() or []})
                if role.group.name!=d["name"]:
                    role.group.name=d["name"]; role.group.save(update_fields=["name"])
                    RoleNameReservation.objects.filter(role=role,is_current=True).update(is_current=False)
                    RoleNameReservation.objects.create(role=role,name=d["name"],is_current=True)
            else:
                from django.contrib.auth.models import Group
                group=Group.objects.create(name=d["name"]); role=WMSRole.objects.create(group=group,role_type=d["role_type"],description=d["description"])
                RoleNameReservation.objects.create(role=role,name=d["name"],is_current=True); before={}
            ct=ContentType.objects.get_for_model(WMSPermissionAnchor)
            perms=Permission.objects.filter(content_type=ct,codename__in=d["permissions"])
            if perms.count()!=len(d["permissions"]): raise ValidationError("权限目录缺少权限记录，请重试权限初始化。")
            role.group.permissions.set(perms)
            after={"name":role.group.name,"description":role.description,"role_type":role.role_type,"permissions":sorted(d["permissions"])}
            if not before:
                create_management_audit(operation_type="ROLE_CREATE",module="ROLE",object_type="WMSRole",object_id=role.pk,object_code=role.group.name,description="创建角色",operator=request.user,after=after)
            else:
                if any(before[key] != after[key] for key in ("name", "description", "role_type")):
                    create_management_audit(operation_type="ROLE_UPDATE",module="ROLE",object_type="WMSRole",object_id=role.pk,object_code=role.group.name,description="编辑角色信息",operator=request.user,before={key:before[key] for key in ("name", "description", "role_type")},after={key:after[key] for key in ("name", "description", "role_type")})
                if before["permissions"] != after["permissions"]:
                    create_management_audit(operation_type="ROLE_PERMISSIONS",module="ROLE",object_type="WMSRole",object_id=role.pk,object_code=role.group.name,description="修改角色权限",operator=request.user,before={"permissions":before["permissions"]},after={"permissions":after["permissions"]})
        return redirect("role_list")
    return render(request,"hello/management_form.html",{"title":"编辑角色" if role else "创建角色","form":form,"permission_catalog":CATALOG,"selected_permissions":form["permissions"].value() or []})

def role_toggle(request,role_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_roles"); role=get_object_or_404(WMSRole.objects.select_related("group"),pk=role_id)
    if role.role_type==WMSRole.RoleType.SYSTEM_PRESET or (role.role_type==WMSRole.RoleType.ADMINISTRATOR and request.user.wms_profile.user_type!=UserProfile.UserType.SUPER_ADMIN): raise PermissionDenied
    expected=int(request.POST.get("version",-1)); new=not role.is_active
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        try:
            compare_and_swap(WMSRole,role.pk,expected,{"is_active":new},{"is_active":role.is_active})
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("role_list")
        create_management_audit(operation_type="ROLE_STATUS",module="ROLE",object_type="WMSRole",object_id=role.pk,object_code=role.group.name,description="启用/停用角色",operator=request.user,before={"is_active":not new},after={"is_active":new})
    return redirect("role_list")

def warehouse_list(request):
    _gate(request,"manage_warehouses"); qs=accessible_warehouses(request.user,include_inactive=True).annotate(sku_count=__import__('django.db.models',fromlist=['Count']).Count('locations__inventories__customer_product',distinct=True,filter=__import__('django.db.models',fromlist=['Q']).Q(locations__inventories__status=InventoryStatus.AVAILABLE)),authorized_employee_count=__import__('django.db.models',fromlist=['Count']).Count('authorized_profiles',distinct=True),available_quantity=__import__('django.db.models',fromlist=['Sum']).Sum('locations__inventories__quantity',filter=__import__('django.db.models',fromlist=['Q']).Q(locations__inventories__status=InventoryStatus.AVAILABLE))).order_by("code")
    q=request.GET.get("q",""); kind=request.GET.get("type",""); active=request.GET.get("active","")
    if q: qs=qs.filter(name__icontains=q) | qs.filter(code__icontains=q)
    country=request.GET.get("country",""); city=request.GET.get("city","")
    if kind: qs=qs.filter(warehouse_type=kind)
    if country: qs=qs.filter(country__icontains=country)
    if city: qs=qs.filter(city__icontains=city)
    if active in ("true","false"): qs=qs.filter(is_active=(active=="true"))
    return _page(request,qs,"hello/warehouse_list.html",{"q":q,"type":kind,"active":active,"country":country,"city":city})

def warehouse_edit(request,warehouse_id=None):
    _gate(request,"manage_warehouses")
    warehouse=get_object_or_404(Warehouse,pk=warehouse_id) if warehouse_id else None
    if warehouse is None and not canonical_super_admin(request.user): raise PermissionDenied("只有 Super Admin 可以创建仓库。")
    if warehouse and not accessible_warehouses(request.user,include_inactive=True).filter(pk=warehouse.pk).exists(): raise PermissionDenied
    initial={k:getattr(warehouse,k) for k in ("code","name","warehouse_type","country","postal_code","city","street_address","contact_name","contact_phone","area","notes","version")} if warehouse else None
    form=WarehouseForm(request.POST or None,initial=initial,warehouse=warehouse)
    if request.method=="POST" and form.is_valid():
        d=form.cleaned_data
        with transaction.atomic():
            require_current_warehouse(request,write=True)
            if warehouse:
                before={k:getattr(warehouse,k) for k in ("code","name","warehouse_type","country","postal_code","city","street_address","contact_name","contact_phone","area","notes","is_active")}
                updates={k:d[k] for k in ("code","name","warehouse_type","country","postal_code","city","street_address","contact_name","contact_phone","area","notes")}
                try:
                    compare_and_swap(Warehouse,warehouse.pk,d["version"],updates)
                except ValidationError as exc:
                    form.add_error(None,exc)
                    return render(request,"hello/management_form.html",{"title":"编辑仓库","form":form})
                current_reservation=WarehouseCodeReservation.objects.filter(warehouse=warehouse,is_current=True).first()
                if before["code"]!=d["code"]:
                    WarehouseCodeReservation.objects.filter(warehouse=warehouse,is_current=True).update(is_current=False)
                if before["code"]!=d["code"] or current_reservation is None:
                    WarehouseCodeReservation.objects.create(warehouse=warehouse,code=d["code"])
            else:
                warehouse=Warehouse.objects.create(**{k:d[k] for k in ("code","name","warehouse_type","country","postal_code","city","street_address","contact_name","contact_phone","area","notes")})
                WarehouseCodeReservation.objects.create(warehouse=warehouse,code=d["code"]); before={}
            after={k:getattr(warehouse,k) for k in ("code","name","warehouse_type","country","postal_code","city","street_address","contact_name","contact_phone","area","notes","is_active")}
            create_management_audit(operation_type="WAREHOUSE_CREATE" if not before else ("WAREHOUSE_CODE" if before.get("code")!=d["code"] else "WAREHOUSE_UPDATE"),module="WAREHOUSE",object_type="Warehouse",object_id=warehouse.pk,object_code=warehouse.code,description="创建/编辑仓库",operator=request.user,before=before,after=after)
        return redirect("warehouse_list")
    return render(request,"hello/management_form.html",{"title":"编辑仓库" if warehouse else "创建仓库","form":form})

def warehouse_toggle(request,warehouse_id):
    if request.method!="POST": raise PermissionDenied
    _gate(request,"manage_warehouses")
    warehouse=get_object_or_404(Warehouse,pk=warehouse_id)
    if not accessible_warehouses(request.user,include_inactive=True).filter(pk=warehouse.pk).exists():
        raise PermissionDenied
    expected=int(request.POST.get("version",-1)); active=not warehouse.is_active
    with transaction.atomic():
        require_current_warehouse(request,write=True)
        try:
            compare_and_swap(Warehouse,warehouse.pk,expected,{"is_active":active},{"is_active":warehouse.is_active})
        except ValidationError as exc:
            messages.error(request," ".join(exc.messages)); return redirect("warehouse_list")
        create_management_audit(operation_type="WAREHOUSE_STATUS",module="WAREHOUSE",object_type="Warehouse",object_id=warehouse.pk,object_code=warehouse.code or warehouse.name,description="启用/停用仓库",operator=request.user,before={"is_active":not active},after={"is_active":active})
    return redirect("warehouse_list")

def warehouse_select(request):
    if request.method=="POST":
        wid=request.POST.get("warehouse_id", "")
        if not wid.isdecimal():
            messages.error(request, "请选择一个有效的当前仓库。")
            return redirect("warehouse_select")
        warehouse=get_object_or_404(accessible_warehouses(request.user),pk=wid)
        profile=request.user.wms_profile; profile.last_warehouse=warehouse; profile.save(update_fields=["last_warehouse"])
        return redirect("home")
    return render(request,"hello/warehouse_select.html",{"warehouses":accessible_warehouses(request.user)})

def warehouse_bootstrap(request):
    if not canonical_super_admin(request.user): raise PermissionDenied
    if Warehouse.objects.exists(): raise PermissionDenied
    return warehouse_edit(request)


@never_cache
def superadmin_password_change(request):
    if not canonical_super_admin(request.user):
        if _profile_json(request):
            return JsonResponse({"message": "没有修改该密码的权限。"}, status=403)
        raise PermissionDenied
    form=SuperAdminPasswordForm(request.POST or None,user=request.user)
    if request.method=="POST" and form.is_valid():
        with transaction.atomic():
            target=User.objects.select_for_update().get(pk=request.user.pk)
            before={"password_changed":False}
            target.set_password(form.cleaned_data["new_password1"]); target.save(update_fields=["password"])
            profile=UserProfile.objects.select_for_update().get(user_id=target.pk)
            profile.auth_version+=1; profile.save(update_fields=["auth_version"])
            create_management_audit(operation_type="SUPER_ADMIN_PASSWORD_CHANGE",module="USER",object_type="User",object_id=target.pk,object_code=target.username,description="Super Admin 自助修改密码",operator=target,before=before,after={"password_changed":True})
        update_session_auth_hash(request,target)
        request.session[AUTH_VERSION_SESSION_KEY]=profile.auth_version
        message = "密码已更新，其他设备的会话已失效。"
        if _profile_json(request):
            return JsonResponse({"message": message})
        messages.success(request, message)
        return redirect("profile")
    if _profile_json(request) and request.method == "POST":
        return JsonResponse({"message": " ".join(
            str(error) for errors in form.errors.values() for error in errors
        )}, status=400)
    return render(request,"hello/management_form.html",{"title":"修改 Super Admin 密码","form":form})


def historical_inbound(request):
    if request.method != "GET": raise PermissionDenied
    require_wms_permission(request.user,"view_inbound_orders")
    warehouse_id=request.GET.get("warehouse_id")
    warehouses=accessible_warehouses(request.user,include_inactive=True).filter(is_active=False)
    warehouse=get_object_or_404(warehouses,pk=warehouse_id) if warehouse_id else None
    orders=InboundOrder.objects.none()
    if warehouse is not None:
        orders=InboundOrder.objects.filter(warehouse=warehouse).select_related("customer","warehouse").order_by("-pk")
    return render(request,"hello/historical_inbound.html",{"warehouses":warehouses,"warehouse":warehouse,"orders":orders})


def historical_inbound_detail(request,order_id):
    if request.method != "GET": raise PermissionDenied
    require_wms_permission(request.user,"view_inbound_orders")
    accessible=accessible_warehouses(request.user,include_inactive=True).filter(is_active=False)
    order=get_object_or_404(InboundOrder.objects.filter(warehouse__in=accessible).select_related("warehouse","customer"),pk=order_id)
    return render(request,"hello/historical_inbound_detail.html",{"order":order,"items":order.items.select_related("customer_product")})


def historical_inventory(request):
    if request.method != "GET": raise PermissionDenied
    require_wms_permission(request.user,"view_inventory_wms")
    warehouse_id=request.GET.get("warehouse_id")
    warehouses=accessible_warehouses(request.user,include_inactive=True).filter(is_active=False)
    warehouse=get_object_or_404(warehouses,pk=warehouse_id) if warehouse_id else None
    rows=Inventory.objects.none(); total=0
    if warehouse is not None:
        rows=Inventory.objects.filter(location__warehouse=warehouse).select_related("location","customer_product","customer_product__customer").order_by("pk")
        total=rows.aggregate(total=Sum("quantity"))["total"] or 0
    return _page(request,rows,"hello/historical_inventory.html",{"warehouses":warehouses,"warehouse":warehouse,"total_quantity":total})
