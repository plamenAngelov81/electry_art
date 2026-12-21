from electry_art.core.breadcrumbs import Breadcrumbs
from electry_art.site_support.forms import InquiryForm
from electry_art.site_support.models import Inquiry
from django.contrib.messages.views import SuccessMessageMixin
from django.urls import reverse_lazy
from django.views import generic
from electry_art.products.product_mixins.product_mixins import SuperuserRequiredMixin
from django.utils.translation import gettext_lazy


class SupportSiteIndexView(generic.TemplateView):
    template_name = 'site_support/site_support_index.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        context["breadcrumbs"] = [
            Breadcrumbs.home(),
            Breadcrumbs.item(gettext_lazy("Support Center")),
        ]

        context['support_links'] = [
            {
                'title': gettext_lazy("Terms of Use"),
                'description': gettext_lazy("Rules for using ElectryArt."),
                'url': reverse_lazy('terms'),
            },
            {
                'title': gettext_lazy("Delivery"),
                'description': gettext_lazy("Shipping methods, costs, and delivery times."),
                'url': reverse_lazy('delivery'),
            },
            {
                'title': gettext_lazy("Returns"),
                'description': gettext_lazy("How to return an order and get a refund."),
                'url': reverse_lazy('returns'),
            },
            {
                'title': gettext_lazy("Privacy"),
                'description': gettext_lazy("How we handle and protect your personal data."),
                'url': reverse_lazy('privacy'),
            },
            {
                'title': gettext_lazy("Inquiry"),
                'description': gettext_lazy("Contact us if you have questions or need support."),
                'url': reverse_lazy('inquiry'),
            },
            {
                'title': gettext_lazy("Cookies"),
                'description': gettext_lazy("Cookie Policy."),
                'url': reverse_lazy('cookie_policy'),
            },
        ]

        return context



class TermsOfUseView(generic.TemplateView):
    template_name = 'site_support/terms.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Terms of Use")),]
        return context


class DeliveryView(generic.TemplateView):
    template_name = 'site_support/delivery.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Delivery")),]
        return context


class ReturnsView(generic.TemplateView):
    template_name = 'site_support/returns.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Returns")),]
        return context


class PrivacyView(generic.TemplateView):
    template_name = 'site_support/privacy.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Privacy")),]
        return context


class CookiePrivacyView(generic.TemplateView):
    template_name = 'site_support/cookie_policy.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Cookies")),]
        return context


class InquiryCreateView(SuccessMessageMixin, generic.CreateView):
    model = Inquiry
    form_class = InquiryForm
    template_name = 'site_support/inquiry_form.html'
    success_url = reverse_lazy('inquiry')
    success_message = gettext_lazy("Your inquiry has been submitted successfully.")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Send an Inquiry")),]
        return context


class InquiryListView(SuperuserRequiredMixin, generic.ListView):
    model = Inquiry
    template_name = 'site_support/inquiry_list.html'
    paginate_by = 10

    def get_queryset(self):
        return Inquiry.objects.all().order_by('-created_at', '-pk')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Customer Inquiries")),]
        return context


class InquiryDetailView(SuperuserRequiredMixin, generic.DetailView):
    model = Inquiry
    template_name = 'site_support/inquiry_detail.html'
    context_object_name = 'inquiry'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["breadcrumbs"] = Breadcrumbs.site_support_path() + [Breadcrumbs.item(gettext_lazy("Inquiry Details")),]
        return context
