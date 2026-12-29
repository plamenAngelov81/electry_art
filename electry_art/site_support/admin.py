from django.contrib import admin

from electry_art.site_support.models import Inquiry


@admin.register(Inquiry)
class InquiryAdmin(admin.ModelAdmin):
    list_display = ('id', 'email', 'created_at')
    search_fields = ('email', 'message')
    list_filter = ('created_at',)
    ordering = ('-created_at', '-pk')
    fields = ('email', 'message', 'created_at')
    readonly_fields = ('email', 'message', 'created_at')
    date_hierarchy = 'created_at'
    list_per_page = 50
    actions = None

    # Inquiries contain customer data. Use the same access policy as the
    # site's inquiry list and preserve the original submitted records.
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
