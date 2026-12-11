from django.contrib import admin

from .models import AdminAccount, AdminRole, AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'actor_email', 'action', 'entity', 'entity_id', 'ip_address')
    list_filter = ('action',)
    search_fields = ('actor_email', 'entity_id')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AdminAccount)
class AdminAccountAdmin(admin.ModelAdmin):
    list_display = ('full_name', 'email', 'role', 'status', 'totp_confirmed', 'last_login_at')
    readonly_fields = [f.name for f in AdminAccount._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AdminRole)
class AdminRoleAdmin(admin.ModelAdmin):
    list_display = ('name', 'key', 'level')
    readonly_fields = ('key', 'is_system')
