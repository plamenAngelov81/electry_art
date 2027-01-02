from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views import View
from electry_art.core.breadcrumbs import Breadcrumbs
from electry_art.core.redirects import safe_referer_url
from electry_art.cart.models import Cart, CartItem
from electry_art.cart.utils import SessionCart, parse_quantity, MAX_QUANTITY
from electry_art.products.models import Product
from django.contrib import messages
from django.utils.translation import gettext
from django.db.models import F
from electry_art.user_profiles.account_lock import AccountWriteLockMixin


class UnifiedCartView(AccountWriteLockMixin, View):
    template_name = 'cart/cart.html'
    # GET can create the user's cart or remove broken cart items.
    locked_methods = ('GET', 'HEAD', 'POST')

    def get(self, request, *args, **kwargs):
        # Logged user
        if request.user.is_authenticated:
            cart, _ = Cart.objects.get_or_create(user=request.user)
            db_items = cart.items.select_related('product')

            items = []
            cart_total = 0
            has_unavailable = False
            for ci in db_items:
                if ci.product is None:
                    # A physically deleted product leaves a nullable cart reference.
                    # Only remove the broken cart row, never an unavailable product.
                    ci.delete()
                    messages.warning(request, gettext("A deleted product was removed from your cart."))
                    continue
                available = ci.product.is_available
                if not available:
                    has_unavailable = True
                row_total = ci.product.price * ci.quantity if available else 0
                items.append({
                    'product': ci.product,
                    'quantity': ci.quantity,
                    'total': row_total,
                    'available': available,
                })
                cart_total += row_total

            context = {
                'breadcrumbs': [Breadcrumbs.home(), Breadcrumbs.cart()],
                'items': items,
                'cart_total': cart_total,
                'checkout_url_name': 'checkout',
                'is_guest': False,
                'has_unavailable': has_unavailable,
            }
            return render(request, self.template_name, context)

        # Guest user
        session_cart = SessionCart(request)
        raw_items = list(session_cart.items())

        product_ids = []
        for pid, _ in raw_items:
            try:
                product_ids.append(int(pid))
            except (TypeError, ValueError):
                continue

        products = Product.objects.in_bulk(product_ids)

        items = []
        cart_total = 0
        has_unavailable = False
        for pid, qty in raw_items:
            try:
                pid_int = int(pid)
                qty_int = int(qty)
            except (TypeError, ValueError):
                continue

            product = products.get(pid_int)
            if not product:
                session_cart.remove(pid)
                messages.warning(request, gettext("A deleted product was removed from your cart."))
                continue

            available = product.is_available
            if not available:
                has_unavailable = True
            row_total = product.price * qty_int if available else 0
            items.append({
                'product': product,
                'quantity': qty_int,
                'total': row_total,
                'available': available,
            })
            cart_total += row_total

        context = {
            'breadcrumbs': [Breadcrumbs.home(), Breadcrumbs.cart()],
            'items': items,
            'cart_total': cart_total,
            'checkout_url_name': 'guest_checkout',
            'is_guest': True,
            'has_unavailable': has_unavailable,
        }
        return render(request, self.template_name, context)


class AddToCartView(AccountWriteLockMixin, View):
    @staticmethod
    def post(request, pk, *args, **kwargs):
        product = get_object_or_404(Product, pk=pk)

        if not product.is_available:
            messages.error(request, gettext("Product '%(product_name)s' is currently not available.") % {"product_name": product.name})
            return redirect(safe_referer_url(request, reverse("product list")))

        if request.user.is_authenticated:
            cart, _ = Cart.objects.get_or_create(user=request.user)

            cart_item, created = CartItem.objects.get_or_create(
                cart=cart,
                product=product,
            )

            if not created:
                # Increment in PostgreSQL, avoiding lost updates from concurrent adds.
                # The unique (cart, product) constraint and get_or_create()
                # handle competing attempts to create the first row.
                updated = CartItem.objects.filter(
                    pk=cart_item.pk, quantity__lt=MAX_QUANTITY,
                ).update(quantity=F("quantity") + 1)
                if not updated:
                    messages.error(request, gettext("Quantity must be a positive whole number within the supported range."))
        else:
            try:
                SessionCart(request).add(pk)
            except ValueError:
                messages.error(request, gettext("Quantity must be a positive whole number within the supported range."))

        return redirect(safe_referer_url(request, reverse("product list")))


class RemoveFromCartView(AccountWriteLockMixin, View):
    """
    pk = product_id (works for both logged + guest)
    """
    @staticmethod
    def post(request, pk, *args, **kwargs):
        if request.user.is_authenticated:
            cart, _ = Cart.objects.get_or_create(user=request.user)
            CartItem.objects.filter(cart=cart, product_id=pk).delete()
        else:
            SessionCart(request).remove(pk)

        return redirect('cart_view')


class UpdateCartItemView(AccountWriteLockMixin, View):
    """
    pk = product_id (works for both logged + guest)
    """
    @staticmethod
    def post(request, pk, *args, **kwargs):
        try:
            quantity = parse_quantity(request.POST.get("quantity"))
        except ValueError:
            messages.error(request, gettext("Quantity must be a positive whole number within the supported range."))
            return redirect("cart_view")

        if request.user.is_authenticated:
            cart, _ = Cart.objects.get_or_create(user=request.user)
            item = get_object_or_404(CartItem, cart=cart, product_id=pk)

            product = item.product

            if not product or not product.is_available:
                messages.error(request, gettext("This product cannot be updated while unavailable."))
                return redirect("cart_view")

            item.quantity = quantity
            item.save(update_fields=["quantity"])

        else:
            product = get_object_or_404(Product, pk=pk)

            if not product.is_available:
                messages.error(request, gettext("This product cannot be updated while unavailable."))
                return redirect("cart_view")

            SessionCart(request).update(pk, quantity)

        return redirect("cart_view")
