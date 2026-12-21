from django import forms
from django.utils.translation import gettext_lazy

from electry_art.site_support.models import Inquiry


class InquiryForm(forms.ModelForm):
    class Meta:
        model = Inquiry
        fields = ['email', 'message']

        widgets = {
            'email': forms.EmailInput(attrs={
                'class': 'form-control',
                'placeholder': gettext_lazy("Your Email"),
            }),
            'message': forms.Textarea(attrs={
                'class': 'form-control',
                'placeholder': gettext_lazy("Your message..."),
                'rows': 5,
            }),
        }

        labels = {
            'email': gettext_lazy("Email"),
            'message': gettext_lazy("Message"),
        }
