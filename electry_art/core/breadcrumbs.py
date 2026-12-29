from django.urls import reverse
from django.utils.translation import gettext_lazy


class Breadcrumbs:
    """Helper class for building breadcrumb navigation."""

    @staticmethod
    def item(title, url=""):
        """
        Create a custom breadcrumb item.

        Example:
            Breadcrumbs.item(product.name)
            Breadcrumbs.item(gettext_lazy("Edit"), reverse("product edit", kwargs={"pk": 1}))
        """
        return {
            "title": title,
            "url": url,
        }

    @staticmethod
    def home():
        """Home page."""
        return Breadcrumbs.item(
            gettext_lazy("Home"),
            reverse("index"),
        )

    @staticmethod
    def products():
        """Products list."""
        return Breadcrumbs.item(
            gettext_lazy("Products"),
            reverse("product list"),
        )

    @staticmethod
    def wishlist():
        """Wishlist page."""
        return Breadcrumbs.item(
            gettext_lazy("Likes"),
            reverse("wishlist"),
        )

    @staticmethod
    def search():
        """Search results."""
        return Breadcrumbs.item(
            gettext_lazy("Search"),
        )

    @staticmethod
    def products_path():
        return [
            Breadcrumbs.home(),
            Breadcrumbs.products(),
        ]

    @staticmethod
    def cart():
        return Breadcrumbs.item(gettext_lazy("Cart"), reverse("cart_view"))

    @staticmethod
    def checkout_path(*, guest=False):
        title = gettext_lazy("Guest Checkout") if guest else gettext_lazy("Checkout")
        return [
            Breadcrumbs.home(),
            Breadcrumbs.cart(),
            Breadcrumbs.item(title),
        ]

    @staticmethod
    def order_history():
        return Breadcrumbs.item(gettext_lazy("My Orders"), reverse("order_history"))

    @staticmethod
    def support():
        return Breadcrumbs.item(
            gettext_lazy("Support Center"),
            reverse("site-support-index"),
        )

    @staticmethod
    def terms():
        return Breadcrumbs.item(gettext_lazy("Terms"))

    @staticmethod
    def delivery():
        return Breadcrumbs.item(gettext_lazy("Delivery"))

    @staticmethod
    def returns():
        return Breadcrumbs.item(gettext_lazy("Returns"))

    @staticmethod
    def privacy():
        return Breadcrumbs.item(gettext_lazy("Privacy"))

    @staticmethod
    def cookie_policy():
        return Breadcrumbs.item(gettext_lazy("Cookies"))

    @staticmethod
    def site_support_path():
        return [
            Breadcrumbs.home(),
            Breadcrumbs.support(),
        ]

    @staticmethod
    def inquiry():
        return Breadcrumbs.item(gettext_lazy('Inquiry'))

    @staticmethod
    def inquiry_create():
        return Breadcrumbs.item(gettext_lazy("Send an Inquiry"))

    @staticmethod
    def inquiry_details():
        return Breadcrumbs.item(gettext_lazy('Inquiry Details'))