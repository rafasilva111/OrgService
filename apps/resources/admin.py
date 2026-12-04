from django.contrib import admin

from apps.resources.models import Equipment, Facility, Material, Supplier, Vehicle

COMMON = ("name", "code", "organization", "service", "active")


@admin.register(Vehicle)
class VehicleAdmin(admin.ModelAdmin):
    list_display = (*COMMON, "license_plate", "make", "model", "fuel_type", "status")
    list_filter = ("fuel_type", "status", "active")
    search_fields = ("name", "code", "license_plate", "make", "model")


@admin.register(Equipment)
class EquipmentAdmin(admin.ModelAdmin):
    list_display = (*COMMON, "equipment_type", "serial_number", "status")
    list_filter = ("status", "active")
    search_fields = ("name", "code", "serial_number", "equipment_type")


@admin.register(Material)
class MaterialAdmin(admin.ModelAdmin):
    list_display = (*COMMON, "quantity_on_hand", "unit", "reorder_level")
    list_filter = ("active",)
    search_fields = ("name", "code")


@admin.register(Facility)
class FacilityAdmin(admin.ModelAdmin):
    list_display = (*COMMON, "address", "postal_code", "capacity")
    list_filter = ("active",)
    search_fields = ("name", "code", "address")


@admin.register(Supplier)
class SupplierAdmin(admin.ModelAdmin):
    list_display = (*COMMON, "vat_number", "contact_name", "email", "category")
    list_filter = ("active",)
    search_fields = ("name", "code", "vat_number", "contact_name")
