from django.urls import path

from . import views

urlpatterns = [
    path("login", views.login_view, name="login"),
    path("logout", views.logout_view, name="logout"),
    path("akun/ubah-password", views.password_change, name="password.change"),
    path("akun/tanda-tangan", views.signature_manage, name="signature.manage"),
    path("pengaturan/pengguna", views.users_index, name="users.index"),
    path("pengaturan/pengguna/create", views.users_create, name="users.create"),
    path("pengaturan/pengguna/<int:pk>/edit", views.users_edit, name="users.edit"),
    path("pengaturan/pengguna/<int:pk>/hapus", views.users_destroy, name="users.destroy"),
    path("pengaturan/pengguna/<int:pk>/toggle-status", views.users_toggle_status, name="users.toggle_status"),
    path("pengaturan/pengguna/<int:pk>/reset-password", views.users_reset_password, name="users.reset_password"),
    path("pengaturan/pengguna/akses", views.users_permissions, name="users.permissions"),
]
