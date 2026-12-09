from django.contrib import admin
from django.db import models
from import_export.admin import ImportExportMixin

from .models import Book, Subject, Image
from .widgets import EasyMDEWidget


class BooksAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'title', 'author', 'translator', 'publisher', 'pub_date', 'disclosure')
    list_editable = ('disclosure',)
    search_fields = ('title', 'author', 'translator', 'publisher')
    list_display_links = ('title',)
    list_filter = ('disclosure', 'pub_date')
    formfield_overrides = {
        models.TextField: {'widget': EasyMDEWidget}
    }


class ImagesInline(admin.StackedInline):
    model = Image
    extra = 1


class SubjectAdmin(ImportExportMixin, admin.ModelAdmin):
    list_display = ('id', 'book', 'seq', 'title', 'level', 'created', 'updated')
    list_display_links = ('title',)
    search_fields = ('title', 'content')
    list_filter = ('book',)
    list_select_related = ('book',)
    inlines = (ImagesInline,)
    formfield_overrides = {
        models.TextField: {'widget': EasyMDEWidget}
    }


admin.site.register(Book, BooksAdmin)
admin.site.register(Subject, SubjectAdmin)
