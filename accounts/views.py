"""註冊、登入、個人資料設定。"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import login, logout, views as auth_views
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.decorators.http import require_GET, require_POST

from core import services

from .guest import start_guest
from .net import client_ip

from . import password_reset
from .forms import DeleteAccountForm, ProfileForm, ResetConfirmForm, ResetRequestForm, SignupForm, style_fields
from .models import Profile


def signup(request: HttpRequest) -> HttpResponse:
    """建立正式帳號（全新帳號，不沿用訪客的展示資料），完成後前往個人資料設定。"""
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        Profile.objects.create(user=user)
        login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        messages.success(request, "註冊成功！先填寫個人資料，我們幫你算每日目標")
        return redirect(reverse_lazy("accounts:profile") + "?setup=1")
    return render(request, "accounts/signup.html", {"form": form, "nav": "me"})


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    extra_context = {"nav": "me"}

    def get_form(self, form_class=None):  # type: ignore[no-untyped-def]
        form = super().get_form(form_class)
        style_fields(form)
        form.fields["username"].widget.attrs.update({"autocapitalize": "none"})
        return form


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:profile")
    extra_context = {"nav": "me"}

    def get_form(self, form_class=None):  # type: ignore[no-untyped-def]
        form = super().get_form(form_class)
        style_fields(form)
        return form

    def form_valid(self, form):  # type: ignore[no-untyped-def]
        messages.success(self.request, "密碼已更新")
        return super().form_valid(form)


@login_required
def profile(request: HttpRequest) -> HttpResponse:
    """個人資料設定。訪客也可以修改（影響展示資料的目標計算）。"""
    prof = services.get_profile(request.user)
    form = ProfileForm(request.POST or None, instance=prof)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "個人資料已儲存")
        return redirect("core:home" if request.GET.get("setup") else "accounts:profile")
    preview = form.instance if not form.is_bound or form.is_valid() else prof
    ctx = {"form": form, "profile": prof, "preview": preview, "setup": bool(request.GET.get("setup")), "nav": "me"}
    return render(request, "accounts/profile.html", ctx)


@login_required
@require_POST
def profile_preview(request: HttpRequest) -> HttpResponse:
    """依表單目前的值即時計算目標（不儲存），給 HTMX 更新預覽區塊。"""
    prof = services.get_profile(request.user)
    form = ProfileForm(request.POST, instance=Profile(user=request.user, is_guest=prof.is_guest))
    form.is_valid()  # 只為了把能解析的欄位填進 instance；錯誤由正式送出時顯示
    return render(request, "accounts/partials/goal_preview.html", {"preview": form.instance})


@login_required
@require_POST
def reset_guest(request: HttpRequest) -> HttpResponse:
    """訪客重設展示資料。正式會員不能用（避免誤刪真實紀錄）。"""
    if services.get_profile(request.user).is_guest:
        services.reset_guest(request.user)
        messages.success(request, "展示資料已重設")
    return redirect("core:home")


def reset_request(request: HttpRequest) -> HttpResponse:
    """忘記密碼第 1 步：輸入帳號，驗證碼送到開發者的 Discord。"""
    form = ResetRequestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"].strip()
        try:
            password_reset.request_reset(username, client_ip(request))
        except password_reset.ResetError as e:
            form.add_error(None, str(e))
        else:
            request.session["reset_username"] = username
            return redirect("accounts:reset_confirm")
    return render(request, "accounts/reset_request.html", {"form": form, "nav": "me"})


def reset_confirm(request: HttpRequest) -> HttpResponse:
    """忘記密碼第 2 步：輸入開發者告知的驗證碼並設定新密碼。"""
    initial = {"username": request.session.get("reset_username", "")}
    form = ResetConfirmForm(request.POST or None, initial=initial)
    password_form = SetPasswordForm(None, request.POST or None)
    style_fields(password_form)
    if request.method == "POST" and form.is_valid():
        try:
            user = password_reset.confirm_reset(form.cleaned_data["username"].strip(), form.cleaned_data["code"])
        except password_reset.ResetError as e:
            form.add_error(None, str(e))
        else:
            password_form = SetPasswordForm(user, request.POST)
            style_fields(password_form)
            if password_form.is_valid():
                password_form.save()
                password_reset.mark_used(user)
                request.session.pop("reset_username", None)
                messages.success(request, "密碼已重設，請用新密碼登入")
                return redirect("accounts:login")
    ctx = {"form": form, "password_form": password_form, "nav": "me"}
    return render(request, "accounts/reset_confirm.html", ctx)


@require_GET
def welcome(request: HttpRequest) -> HttpResponse:
    """未登入時的首頁：介紹網站，提供註冊、登入、以訪客試用。"""
    if request.user.is_authenticated:
        return redirect("core:home")
    return render(request, "accounts/welcome.html", {"nav": "me"})


@require_POST
def guest_start(request: HttpRequest) -> HttpResponse:
    """按下「以訪客試用」才建立訪客帳號（避免爬蟲連線就建立帳號）。"""
    if not request.user.is_authenticated:
        # 順便清掉過期訪客，不必另外排程也能遵守「7 天未使用就刪除」
        services.purge_stale_guests()
        start_guest(request)
    return redirect("core:home")


@require_GET
def robots_txt(request: HttpRequest) -> HttpResponse:
    lines = ["User-agent: *", "Disallow: /", "Allow: /accounts/welcome/", "Allow: /legal/"]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


@require_GET
def legal(request: HttpRequest) -> HttpResponse:
    """隱私權政策、使用條款與 AI 免責聲明。"""
    return render(request, "accounts/legal.html", {"nav": "me"})


@login_required
def delete_account(request: HttpRequest) -> HttpResponse:
    """刪除帳號與所有紀錄（無法復原）。會員需輸入密碼確認；訪客直接確認即可。"""
    is_guest = services.get_profile(request.user).is_guest
    form = DeleteAccountForm(request.user, request.POST or None)
    if request.method == "POST" and (is_guest or form.is_valid()):
        user = request.user
        logout(request)
        user.delete()  # 所有紀錄都以 CASCADE 一併刪除
        messages.success(request, "帳號與所有資料已刪除")
        return redirect("accounts:welcome")
    return render(request, "accounts/delete_account.html", {"form": form, "is_guest": is_guest, "nav": "me"})
