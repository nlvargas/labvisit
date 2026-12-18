from django.contrib import admin

from .models import DemoEvent, Lab, LabMember, Nurse, NurseSchedule, NurseTimeOff, OpeningHours, ScheduleBlock


class OpeningHoursInline(admin.TabularInline):
    model = OpeningHours
    extra = 0


class ScheduleBlockInline(admin.TabularInline):
    model = ScheduleBlock
    extra = 0
    fields = ["date", "starts", "ends", "reason"]


class LabMemberInline(admin.TabularInline):
    model = LabMember
    extra = 0
    verbose_name = "staff user"


@admin.register(Lab)
class LabAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "phone", "is_active"]
    prepopulated_fields = {"slug": ["name"]}
    inlines = [OpeningHoursInline, ScheduleBlockInline, LabMemberInline]
    fieldsets = [
        (None, {"fields": ["name", "slug", "is_active", "business", "home_visits", "phone", "whatsapp",
                           "whatsapp_phone_number_id"]}),
        ("Style", {"fields": ["brand_color", "font", "corners", "logo", "logo_static", "tagline", "address_line", "website_url",
                              "results_url"]}),
        ("Fonasa", {"fields": ["fonasa_level", "fonasa_bonus_from_price"]}),
        ("Payments", {"fields": ["show_online_payment", "deposit_percent", "deposit_min_clp", "deposit_required"]}),
        ("Reviews", {"fields": ["ask_for_review", "google_review_url"]}),
        ("Demo", {"fields": ["track_visits"]}),
        ("Home visits", {"fields": ["latitude", "longitude", "visit_base_fee_clp", "visit_fee_per_km_clp",
                                    "max_visit_km", "booking_days_ahead", "min_notice_hours", "slot_minutes",
                                    "open_on_holidays"]}),
        ("Routing", {"fields": ["service_base_min", "service_per_tube_min", "service_container_min",
                                "travel_speed_kmh", "detour_factor", "max_sample_age_min", "drop_off_min",
                                "lab_return_ratio", "min_lab_minutes", "discount_share",
                                "discount_max_clp", "discount_min_clp"]}),
    ]


class NurseScheduleInline(admin.TabularInline):
    model = NurseSchedule
    extra = 0


class NurseTimeOffInline(admin.TabularInline):
    model = NurseTimeOff
    extra = 0


@admin.register(Nurse)
class NurseAdmin(admin.ModelAdmin):
    list_display = ["name", "lab", "phone", "is_active"]
    list_filter = ["lab", "is_active"]
    readonly_fields = ["access_token"]
    inlines = [NurseScheduleInline, NurseTimeOffInline]


@admin.register(DemoEvent)
class DemoEventAdmin(admin.ModelAdmin):
    list_display = ["created_at", "lab", "kind", "source", "path", "device", "visitor", "internal", "bot", "ip"]
    list_filter = ["lab", "kind", "internal", "bot", "device", "source"]
    search_fields = ["visitor", "ip", "user_agent", "referer", "path"]
    readonly_fields = [f.name for f in DemoEvent._meta.fields]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False
