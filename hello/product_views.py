import secrets
import time

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.db.models import Prefetch, Q
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe
from hello.models import Customer, CustomerProduct, CustomerProductFNSKU
from hello.product_import import ProductImportError, confirm_product_import, precheck_product_file
from hello.services.lingxing_sku import LingxingError, configured_credentials, fetch_catalog
from hello.services.lingxing_sku_match import summarize_catalog_match
from hello.services.lingxing_sku_save import (
    CatalogSaveError, PREVIEW_TTL_SECONDS, build_plan, confirm_catalog_save, normalize_rows, preview_groups,
)
from hello.services.product_stock import add_product_stock
from hello.services.wms_permissions import canonical_super_admin, has_wms_permission, require_wms_permission
from hello.snapshot_uploads import discard_staged_upload, stage_uploaded_file, staged_upload_path

SESSION_KEY = "customer_product_import"
LINGXING_PREVIEW_KEY = "lingxing_sku_save_preview"

def product_list(request):
    require_wms_permission(request.user, "view_customer_products")
    sku = request.GET.get("sku", "").strip()
    fnsku = request.GET.get("fnsku", "").strip()
    customer_id = request.GET.get("customer", "").strip()
    products = CustomerProduct.objects.select_related("customer").prefetch_related(
        Prefetch("fnskus", queryset=CustomerProductFNSKU.objects.order_by("pk"))
    ).order_by("customer__name", "customer_sku", "pk")
    if sku: products = products.filter(customer_sku__icontains=sku)
    if fnsku: products = products.filter(fnskus__fnsku__icontains=fnsku).distinct()
    if customer_id.isdecimal(): products = products.filter(customer_id=int(customer_id))
    page_size_choices = (20, 50, 100, 200)
    try:
        page_size = int(request.GET.get("page_size", 20))
    except (TypeError, ValueError):
        page_size = 20
    if page_size not in page_size_choices:
        page_size = 20

    paginator = Paginator(products, page_size)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_obj.object_list = list(page_obj.object_list)
    add_product_stock(page_obj.object_list, request.current_warehouse)
    query = request.GET.copy(); query.pop("page", None)
    query["page_size"] = str(page_size)
    if paginator.num_pages <= 7:
        page_numbers = list(paginator.page_range)
    else:
        visible_pages = {1, paginator.num_pages}
        visible_pages.update(
            range(
                max(1, page_obj.number - 2),
                min(paginator.num_pages, page_obj.number + 2) + 1,
            )
        )
        page_numbers = []
        previous_page = None
        for page_number in sorted(visible_pages):
            if previous_page is not None:
                gap = page_number - previous_page - 1
                if gap == 1:
                    page_numbers.append(previous_page + 1)
                elif gap > 1:
                    page_numbers.append("ellipsis")
            page_numbers.append(page_number)
            previous_page = page_number
    return render(request, "hello/customer_product_list.html", {
        "page_obj": page_obj, "paginator": paginator, "page_numbers": page_numbers,
        "page_size": page_size, "page_size_choices": page_size_choices,
        "customers": Customer.objects.order_by("name"), "sku": sku, "fnsku": fnsku,
        "customer_id": customer_id, "filter_query": query.urlencode(),
        "can_manage": _has_manage_permission(request.user),
        "can_preview_lingxing": canonical_super_admin(request.user),
    })

def _has_manage_permission(user):
    from hello.services.wms_permissions import has_wms_permission
    return has_wms_permission(user, "manage_customer_products")

def product_import(request):
    require_wms_permission(request.user, "manage_customer_products")
    preview = None
    upload_name = ""
    if request.method == "POST" and request.POST.get("action") == "confirm":
        staged = request.session.get(SESSION_KEY) or {}
        token, upload_name = staged.get("token"), staged.get("filename", "")
        if not token:
            messages.error(request, "预检查已失效，请重新上传文件。")
            return redirect("customer_product_import")
        try:
            path = staged_upload_path(token, upload_name)
            preview = precheck_product_file(path)
            if preview["errors"]:
                messages.error(request, "文件存在错误，不能确认导入。")
            else:
                result = confirm_product_import(preview)
                discard_staged_upload(token)
                request.session.pop(SESSION_KEY, None)
                messages.success(request, f"导入完成：新增 {result['create_count']}，更新 {result['update_count']}，未变化 {result['unchanged_count']}。")
                return redirect("customer_product_list")
        except (ValidationError, ProductImportError) as error:
            preview = None
            messages.error(request, str(error))
            discard_staged_upload(token)
            request.session.pop(SESSION_KEY, None)
    elif request.method == "POST" and request.FILES.get("file"):
        old = request.session.get(SESSION_KEY) or {}
        discard_staged_upload(old.get("token"))
        try:
            token, upload_name = stage_uploaded_file(request.FILES["file"])
            request.session[SESSION_KEY] = {"token": token, "filename": upload_name}
            preview = precheck_product_file(staged_upload_path(token, upload_name))
        except (ValidationError, ProductImportError) as error:
            messages.error(request, str(error))
            if 'token' in locals(): discard_staged_upload(token)
    elif request.method == "POST":
        messages.error(request, "请选择一个 .xlsx 文件。")
    elif request.session.get(SESSION_KEY):
        staged = request.session[SESSION_KEY]
        upload_name = staged.get("filename", "")
        try: preview = precheck_product_file(staged_upload_path(staged["token"], upload_name))
        except (ValidationError, ProductImportError) as error:
            messages.error(request, str(error)); request.session.pop(SESSION_KEY, None)
    return render(request, "hello/customer_product_import.html", {
        "preview": preview, "filename": upload_name,
        "can_confirm": bool(preview and not preview["errors"]),
    })


@never_cache
@require_POST
def lingxing_sku_preview(request):
    if not canonical_super_admin(request.user):
        return render(request, "hello/lingxing_sku_preview.html", {"error": "仅超级管理员可预览领星租户商品。"}, status=403)
    if request.POST.get("action") == "save":
        return _save_lingxing_preview(request)
    request.session.pop(LINGXING_PREVIEW_KEY, None)
    key, secret = configured_credentials()
    if not key or not secret:
        return render(request, "hello/lingxing_sku_preview.html", {"error": "当前服务还没配置领星 API 凭证。请在服务器环境配置，不要把密钥填到网页或提交到 GitHub。"}, status=503)
    try:
        rows, pages = fetch_catalog(key, secret)
    except LingxingError as exc:
        return render(request, "hello/lingxing_sku_preview.html", {"error": str(exc)}, status=502)
    comparison = summarize_catalog_match(
        rows, Customer.objects.values_list("pk", "code"),
        CustomerProduct.objects.values_list("customer_id", "customer_sku"),
    )
    normalized = normalize_rows(rows)
    plan, _ = build_plan(normalized)
    nonce = ""
    if plan["changes"]:
        nonce = secrets.token_urlsafe(24)
        request.session[LINGXING_PREVIEW_KEY] = {
            "nonce": nonce, "user_id": request.user.pk, "expires": time.time() + PREVIEW_TTL_SECONDS,
            "signature": plan["signature"], "rows": normalized,
        }
    return render(request, "hello/lingxing_sku_preview.html", {
        "row_count": len(rows), "pages": pages, **comparison,
        "groups": preview_groups(plan), "nonce": nonce, "unchanged": plan["unchanged"],
        "save_skipped": plan["skipped"], "has_preview": True,
    })


def _save_lingxing_preview(request):
    pending = request.session.get(LINGXING_PREVIEW_KEY, {})
    nonce = request.POST.get("nonce", "")
    if (not nonce or not nonce.isascii() or not secrets.compare_digest(pending.get("nonce", ""), nonce)
            or pending.get("user_id") != request.user.pk
            or pending.get("expires", 0) <= time.time()):
        return render(request, "hello/lingxing_sku_preview.html", {
            "error": "保存凭证已失效，请重新拉取并确认预览。"
        }, status=409)
    try:
        result = confirm_catalog_save(pending["rows"], pending["signature"], request.user)
    except (CatalogSaveError, IntegrityError, OperationalError):
        request.session.pop(LINGXING_PREVIEW_KEY, None)
        return render(request, "hello/lingxing_sku_preview.html", {
            "error": "未保存：本地商品可能已变化或数据库暂时忙，请重新拉取。"
        }, status=409)
    request.session.pop(LINGXING_PREVIEW_KEY, None)
    return render(request, "hello/lingxing_sku_preview.html", {"saved": result})



@never_cache
@require_safe
def customer_directory(request):
    if not any(has_wms_permission(request.user, perm) for perm in ("view_customer_products", "manage_users")):
        raise PermissionDenied
    keyword = request.GET.get("q", "").strip()[:100]
    customers = Customer.objects.order_by("code", "name", "pk")
    if keyword:
        customers = customers.filter(Q(code__icontains=keyword) | Q(name__icontains=keyword))
    page = Paginator(customers, 50).get_page(request.GET.get("page"))
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "hello/customer_directory.html", {
        "page_obj": page, "keyword": keyword, "filter_query": query.urlencode(),
    })
