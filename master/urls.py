from django.urls import path

from . import views

urlpatterns = [
    path("pengaturan/master", views.master_root),
    # rute palet dan lokasi harus sebelum rute generik <str:type>
    path("pengaturan/master/palet", views.pallets_index, name="master.pallets"),
    path("pengaturan/master/palet/label", views.pallets_labels, name="master.pallets.labels"),
    path("pengaturan/master/palet/<int:pk>/aktif", views.pallets_toggle, name="master.pallets.toggle"),
    path("pengaturan/master/palet/<int:pk>/hapus", views.pallets_destroy, name="master.pallets.destroy"),
    path("pengaturan/master/lokasi", views.locations_index, name="master.locations"),
    path("pengaturan/master/lokasi/label", views.locations_labels, name="master.locations.labels"),
    path("pengaturan/master/lokasi/<int:pk>/ubah", views.locations_update, name="master.locations.update"),
    path("pengaturan/master/lokasi/<int:pk>/aktif", views.locations_toggle, name="master.locations.toggle"),
    path("pengaturan/master/lokasi/<int:pk>/hapus", views.locations_destroy, name="master.locations.destroy"),
    path("pengaturan/master/<str:type>", views.master_index, name="master.index"),
    path("pengaturan/master/<str:type>/<int:pk>/ubah", views.master_update, name="master.update"),
    path("pengaturan/master/<str:type>/<int:pk>/hapus", views.master_destroy, name="master.destroy"),
]
