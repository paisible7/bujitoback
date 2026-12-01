from django.contrib import admin

from .models import Advertisement


@admin.register(Advertisement)
class AdvertisementAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'title',
        'has_image',
        'has_video',
        'sort_order',
        'is_active',
        'created_at',
    )
    list_filter = ('is_active',)
    search_fields = ('title',)
    ordering = ('sort_order', '-created_at')
    readonly_fields = ('created_at', 'updated_at')

    @admin.display(boolean=True, description='Image')
    def has_image(self, obj):
        return bool(obj.image)

    @admin.display(boolean=True, description='Vidéo')
    def has_video(self, obj):
        return bool(obj.video)
