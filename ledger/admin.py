from django.contrib import admin

from .models import Account, JournalEntry, JournalLine


class LineInline(admin.TabularInline):
    model = JournalLine
    extra = 0
    can_delete = False
    readonly_fields = ('account', 'debit', 'credit', 'party_type', 'party_id', 'memo')


@admin.register(JournalEntry)
class EntryAdmin(admin.ModelAdmin):
    list_display = ('date', 'ref', 'source', 'description', 'town')
    search_fields = ('ref', 'description')
    inlines = [LineInline]

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register(Account)
