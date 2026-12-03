from django.shortcuts import redirect


class LoginRequiredMiddleware:

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):

        # 登录和退出页面不需要登录
        if request.path.startswith("/accounts/"):
            return self.get_response(request)

        # 已登录用户正常访问
        if request.user.is_authenticated:
            return self.get_response(request)

        # 未登录用户跳转到登录页面
        return redirect(f"/accounts/login/?next={request.path}")
