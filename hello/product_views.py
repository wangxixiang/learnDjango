from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.shortcuts import redirect, render
from hello.models import Customer, CustomerProduct, CustomerProductFNSKU
from hello.product_import import ProductImportError, confirm_product_import, precheck_product_file
from hello.services.product_stock import add_product_stock
from hello.services.wms_permissions import require_wms_permission
from hello.snapshot_uploads import discard_staged_upload, stage_uploaded_file, staged_upload_path

SESSION_KEY = "customer_product_import"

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
