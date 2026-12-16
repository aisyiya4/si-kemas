from django.shortcuts import render
from django.urls import reverse


def dashboard(request):
    user_name = "Pengguna"
    if request.user.is_authenticated:
        user_name = request.user.get_full_name() or request.user.get_username()

    initials = "".join([part[0].upper() for part in user_name.split()[:2]]) or "U"

    links = [
        {"label": "Dashboard", "url": reverse("dashboard:home"), "icon": "dashboard"},
        {"label": "Profile", "url": "#", "icon": "user"},
        {"label": "Settings", "url": "#", "icon": "settings"},
        {"label": "Kembali ke WMS", "url": reverse("dashboard"), "icon": "logout"},
    ]

    context = {
        "sidebar_links": links,
        "user_display_name": user_name,
        "user_initials": initials,
    }
    return render(request, "dashboard/dashboard.html", context)
