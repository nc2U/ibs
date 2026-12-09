from django import forms

from .models import Book, Subject, Image
from .widgets import EasyMDEWidget


class BookForm(forms.ModelForm):
    class Meta:
        model = Book
        fields = ('title', 'disclosure', 'author', 'translator', 'publisher', 'pub_date', 'description')
        widgets = {
            'description': EasyMDEWidget(),
        }


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ('title', 'level', 'content')
        widgets = {
            'content': EasyMDEWidget(),
        }


class ImageForm(forms.ModelForm):
    class Meta:
        model = Image
        fields = ('image',)


ImageFormSet = forms.models.inlineformset_factory(Subject, Image, form=ImageForm, extra=1)
