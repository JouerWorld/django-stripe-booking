from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm

from .models import DEMO_DOMAIN, VISITOR_NAME, User


class LoginForm(AuthenticationForm):
    username = forms.EmailField(
        label="メールアドレス", widget=forms.EmailInput(attrs={"autocomplete": "email"})
    )

    def clean_username(self):
        return self.cleaned_data["username"].lower()


class SignupForm(BaseUserCreationForm):
    class Meta:
        model = User
        fields = ["name", "email"]
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if settings.DEMO_MODE:
            # 名前は店舗の画面でほかの訪問者にも見える。見本では自由に書かせない
            del self.fields["name"]
            self.instance.name = VISITOR_NAME

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if email.endswith(DEMO_DOMAIN):
            raise forms.ValidationError("このアドレスは、見本が自動で作る利用者のために空けています。")
        if settings.DEMO_MODE and not email.endswith("@example.com"):
            raise forms.ValidationError(
                "見本サイトのため、実在のアドレスは登録できません。末尾が @example.com の架空のアドレスを入れてください。"
            )
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("このメールアドレスは登録済みです。ログインしてください。")
        return email
