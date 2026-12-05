from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password
from django.utils.text import slugify
from hello.models import UserProfile, WMSRole, Warehouse
from hello.permission_catalog import CATALOG, BY_CODE
from hello.services.account_security import generate_temporary_password

User = get_user_model()

class UserCreateForm(forms.Form):
    username = forms.CharField(max_length=150)
    email = forms.EmailField(required=False)
    full_name = forms.CharField(max_length=150)
    phone = forms.CharField(max_length=30, required=False)
    user_type = forms.ChoiceField(choices=[(UserProfile.UserType.NORMAL_USER, "普通员工"), (UserProfile.UserType.SYSTEM_ADMIN, "系统管理员")])
    roles = forms.ModelMultipleChoiceField(queryset=WMSRole.objects.none(), required=False)
    warehouses = forms.ModelMultipleChoiceField(queryset=Warehouse.objects.none(), required=False)
    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.actor = actor
        self.fields["roles"].queryset = WMSRole.objects.filter(is_active=True).exclude(role_type="SYSTEM_PRESET")
        self.fields["warehouses"].queryset = Warehouse.objects.filter(is_active=True)
        if actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            self.fields["user_type"].choices = [(UserProfile.UserType.NORMAL_USER, "普通员工")]
            self.fields["roles"].queryset = self.fields["roles"].queryset.filter(role_type="BUSINESS")
            self.fields["warehouses"].queryset = self.fields["warehouses"].queryset.filter(authorized_profiles=actor.wms_profile).distinct()
    def clean_username(self):
        value = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=value).exists(): raise ValidationError("用户名已存在。")
        return value
    def clean(self):
        data = super().clean()
        if data.get("user_type") == UserProfile.UserType.PENDING and (data.get("roles") or data.get("warehouses")):
            raise ValidationError("待确认账号不能分配角色或仓库。")
        if any(r.role_type == WMSRole.RoleType.ADMINISTRATOR for r in data.get("roles", [])) and data.get("user_type") != UserProfile.UserType.SYSTEM_ADMIN:
            raise ValidationError("管理员角色只能分配给系统管理员。")
        if data.get("user_type") == UserProfile.UserType.SYSTEM_ADMIN and self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            raise ValidationError("只有 Super Admin 可以创建系统管理员。")
        if self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            allowed = set(self.actor.wms_profile.warehouses.filter(is_active=True).values_list("pk", flat=True))
            if any(w.pk not in allowed for w in data.get("warehouses", [])):
                raise ValidationError("不能分配自己未获授权的仓库。")
        return data

class UserEditForm(forms.Form):
    email = forms.EmailField(required=False)
    full_name = forms.CharField(max_length=150)
    phone = forms.CharField(max_length=30, required=False)
    user_type = forms.ChoiceField(choices=UserProfile.UserType.choices)
    roles = forms.ModelMultipleChoiceField(queryset=WMSRole.objects.none(), required=False)
    warehouses = forms.ModelMultipleChoiceField(queryset=Warehouse.objects.none(), required=False)
    version = forms.IntegerField(widget=forms.HiddenInput)
    def __init__(self, *args, actor, target, **kwargs):
        super().__init__(*args, **kwargs); self.actor=actor; self.target=target
        self.fields["roles"].queryset=WMSRole.objects.filter(is_active=True).exclude(role_type="SYSTEM_PRESET")
        self.fields["warehouses"].queryset=Warehouse.objects.filter(is_active=True)
        self.fields["warehouses"].queryset |= target.wms_profile.warehouses.all()
        self.fields["user_type"].choices=[(UserProfile.UserType.NORMAL_USER,"普通员工"),(UserProfile.UserType.SYSTEM_ADMIN,"系统管理员"),(UserProfile.UserType.PENDING,"待确认")]
        if actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            self.fields["user_type"].choices=[(UserProfile.UserType.NORMAL_USER,"普通员工"),(UserProfile.UserType.PENDING,"待确认")]
            self.fields["roles"].queryset=self.fields["roles"].queryset.filter(role_type="BUSINESS")
            self.fields["warehouses"].queryset=self.fields["warehouses"].queryset.filter(authorized_profiles=actor.wms_profile).distinct() | target.wms_profile.warehouses.all()
    def clean(self):
        data=super().clean()
        if self.target.wms_profile.user_type == UserProfile.UserType.SUPER_ADMIN:
            raise ValidationError("不能通过用户管理页面修改 Super Admin。")
        if self.actor.pk == self.target.pk and data.get("user_type") != self.target.wms_profile.user_type:
            raise ValidationError("不能修改自己的账号类型。")
        if data.get("user_type") == UserProfile.UserType.PENDING and (data.get("roles") or data.get("warehouses")):
            raise ValidationError("待确认账号不能分配角色或仓库。")
        if any(r.role_type == WMSRole.RoleType.ADMINISTRATOR for r in data.get("roles", [])) and data.get("user_type") != UserProfile.UserType.SYSTEM_ADMIN:
            raise ValidationError("管理员角色只能分配给系统管理员。")
        if data.get("user_type") == UserProfile.UserType.SYSTEM_ADMIN and self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            raise ValidationError("只有 Super Admin 可以管理系统管理员。")
        if self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN and self.target.wms_profile.user_type == UserProfile.UserType.SYSTEM_ADMIN:
            raise ValidationError("不能管理其他系统管理员。")
        existing=set(self.target.wms_profile.warehouses.values_list("pk",flat=True))
        selected=set(w.pk for w in data.get("warehouses",[]))
        inactive=set(Warehouse.objects.filter(pk__in=selected,is_active=False).values_list("pk",flat=True))
        if not inactive.issubset(existing): raise ValidationError("不能新增已停用仓库授权。")
        if self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            allowed=set(self.actor.wms_profile.warehouses.values_list("pk",flat=True))
            if not selected.issubset(allowed): raise ValidationError("不能分配自己未获授权的仓库。")
        return data

class RoleForm(forms.Form):
    name=forms.CharField(max_length=150)
    description=forms.CharField(max_length=255, required=False)
    role_type=forms.ChoiceField(choices=[(WMSRole.RoleType.BUSINESS,"普通业务角色"),(WMSRole.RoleType.ADMINISTRATOR,"管理员角色")])
    permissions=forms.MultipleChoiceField(choices=[(s.codename,f"{s.module} · {s.label}") for s in CATALOG],required=False)
    version=forms.IntegerField(widget=forms.HiddenInput,required=False)
    def __init__(self,*args,actor,role=None,**kwargs):
        super().__init__(*args,**kwargs); self.actor=actor; self.role=role
        if actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            self.fields["role_type"].choices=[(WMSRole.RoleType.BUSINESS,"普通业务角色")]
            self.fields["permissions"].choices=[(s.codename,f"{s.module} · {s.label}") for s in CATALOG if not s.system]
    def clean_name(self):
        value=self.cleaned_data["name"].strip()
        if not value: raise ValidationError("角色名称不能为空。")
        qs=__import__('hello.models',fromlist=['RoleNameReservation']).RoleNameReservation.objects.filter(name__iexact=value)
        if self.role: qs=qs.exclude(role=self.role)
        if qs.exists(): raise ValidationError("此名称已被当前或历史角色使用。")
        return value
    def clean_permissions(self):
        codes=self.cleaned_data["permissions"]
        invalid=[c for c in codes if c not in BY_CODE or not BY_CODE[c].implemented]
        if invalid: raise ValidationError("包含未知或尚未实现的权限。")
        selected=set(codes)
        for code in list(selected):
            dependency=BY_CODE[code].view
            if dependency: selected.add(dependency)
        return selected
    def clean(self):
        data=super().clean()
        if data.get("role_type")==WMSRole.RoleType.ADMINISTRATOR and self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            raise ValidationError("只有 Super Admin 可以创建管理员角色。")
        if data.get("role_type") != WMSRole.RoleType.ADMINISTRATOR and any(BY_CODE[c].system for c in data.get("permissions", [])):
            raise ValidationError("系统管理权限只能配置给管理员角色。")
        if self.role and self.role.role_type==WMSRole.RoleType.SYSTEM_PRESET:
            raise ValidationError("系统预置角色不可修改。")
        if self.role and self.role.role_type==WMSRole.RoleType.ADMINISTRATOR and self.actor.wms_profile.user_type != UserProfile.UserType.SUPER_ADMIN:
            raise ValidationError("无权修改管理员角色。")
        return data

class WarehouseForm(forms.Form):
    code=forms.RegexField(r"^[A-Za-z0-9-]+$",max_length=30)
    name=forms.CharField(max_length=100)
    warehouse_type=forms.ChoiceField(choices=[("OWNED","自营仓"),("THIRD_PARTY","第三方仓"),("FBA","FBA 中转仓"),("RETURNS","退货仓")])
    country=forms.CharField(max_length=100); postal_code=forms.CharField(max_length=30)
    city=forms.CharField(max_length=100); street_address=forms.CharField(max_length=255)
    contact_name=forms.CharField(max_length=150,required=False); contact_phone=forms.CharField(max_length=30,required=False)
    area=forms.DecimalField(max_digits=10,decimal_places=2,required=False); notes=forms.CharField(widget=forms.Textarea,required=False)
    version=forms.IntegerField(widget=forms.HiddenInput,required=False)
    def __init__(self,*args,warehouse=None,**kwargs): super().__init__(*args,**kwargs); self.warehouse=warehouse
    def clean_code(self):
        code=self.cleaned_data["code"].strip().upper()
        qs=Warehouse.objects.filter(code__iexact=code)
        if self.warehouse: qs=qs.exclude(pk=self.warehouse.pk)
        if qs.exists() or __import__('hello.models',fromlist=['WarehouseCodeReservation']).WarehouseCodeReservation.objects.filter(code__iexact=code).exclude(warehouse=self.warehouse).exists(): raise ValidationError("仓库编号已使用或曾经使用，不能复用。")
        return code

class SuperAdminPasswordForm(forms.Form):
    current_password=forms.CharField(widget=forms.PasswordInput)
    new_password1=forms.CharField(widget=forms.PasswordInput)
    new_password2=forms.CharField(widget=forms.PasswordInput)
    def __init__(self,*args,user,**kwargs): super().__init__(*args,**kwargs); self.user=user
    def clean_current_password(self):
        value=self.cleaned_data["current_password"]
        if not self.user.check_password(value): raise ValidationError("当前密码不正确。")
        return value
    def clean(self):
        data=super().clean()
        if data.get("new_password1") and data.get("new_password2") and data["new_password1"]!=data["new_password2"]: raise ValidationError("两次输入的新密码不一致。")
        if data.get("new_password1"):
            try: validate_password(data["new_password1"],user=self.user)
            except ValidationError as exc: self.add_error("new_password1",exc)
        return data
