from django import forms
from django.db.models import Q

from .models import User

# Password awal untuk pengguna baru & hasil reset oleh Superadmin. Wajib diganti saat login pertama.
DEFAULT_PASSWORD = "123"


class UserForm(forms.ModelForm):
    """Data pengguna (tanpa password). Password diatur lewat password default + reset oleh Superadmin."""

    class Meta:
        model = User
        fields = ["name", "username", "role", "is_active"]
        labels = {"name": "Nama", "username": "Username", "role": "Role"}
        error_messages = {
            "username": {
                "unique": "Username sudah digunakan oleh pengguna lain. Silakan gunakan username yang berbeda.",
                "required": "Username wajib diisi.",
            },
            "name": {
                "required": "Nama wajib diisi.",
            },
        }

    def __init__(self, *args, **kwargs):
        kwargs.pop("require_password", None)
        super().__init__(*args, **kwargs)
        self.fields["name"].max_length = 100
        self.fields["is_active"].required = False

    def clean_username(self):
        username = (self.cleaned_data.get("username") or "").strip()
        if not username:
            raise forms.ValidationError("Username wajib diisi.")
        bare = username.lstrip("@")
        if not bare:
            raise forms.ValidationError("Username tidak valid.")
        qs = User.objects.filter(
            Q(username__iexact=username)
            | Q(username__iexact=bare)
            | Q(username__iexact=f"@{bare}")
        )
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        existing = qs.first()
        if existing:
            raise forms.ValidationError(
                f'Username "{username}" sudah digunakan oleh {existing.name} ({existing.username}). Silakan gunakan username lain.'
            )
        return username

    def clean_role(self):
        role = self.cleaned_data["role"]
        if role not in User.ROLES:
            raise forms.ValidationError("Role tidak valid.")
        return role

    def save(self, commit=True):
        user = super().save(commit=False)
        if not user.pk:
            # Pengguna baru: password default, langsung diarahkan ke ubah password saat login pertama
            user.set_password(DEFAULT_PASSWORD)
            user.must_change_password = True
            user.failed_attempts, user.locked_until = 0, None
        if commit:
            user.save()
        return user


class ChangePasswordForm(forms.Form):
    old_password = forms.CharField(label="Password saat ini", strip=False, widget=forms.PasswordInput)
    new_password = forms.CharField(label="Password baru", min_length=8, strip=False, widget=forms.PasswordInput)
    confirm_password = forms.CharField(label="Ulangi password baru", strip=False, widget=forms.PasswordInput)

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_old_password(self):
        pw = self.cleaned_data["old_password"]
        if not self.user.check_password(pw):
            raise forms.ValidationError("Password saat ini salah.")
        return pw

    def clean(self):
        data = super().clean()
        new, confirm = data.get("new_password"), data.get("confirm_password")
        if new and confirm and new != confirm:
            self.add_error("confirm_password", "Konfirmasi password tidak sama.")
        if new and new == DEFAULT_PASSWORD:
            self.add_error("new_password", "Tidak boleh memakai password default.")
        if new and data.get("old_password") and new == data["old_password"]:
            self.add_error("new_password", "Password baru harus berbeda dari password lama.")
        return data
