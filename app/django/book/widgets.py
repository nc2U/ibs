from django import forms


class EasyMDEWidget(forms.Textarea):
    """Client-side EasyMDE Markdown editor widget (no server-side upload endpoint)."""

    class Media:
        css = {
            'all': (
                'https://cdn.jsdelivr.net/npm/easymde@2.20.0/dist/easymde.min.css',
            ),
        }
        js = (
            'https://cdn.jsdelivr.net/npm/easymde@2.20.0/dist/easymde.min.js',
            'book/js/easymde-init.js',
        )

    def __init__(self, attrs=None):
        default_attrs = {'data-easymde': 'true', 'rows': 12}
        if attrs:
            default_attrs.update(attrs)
        super().__init__(attrs=default_attrs)
