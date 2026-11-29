from decimal import Decimal

from django.db import models
from electry_art.products.models import Product
from electry_art.user_profiles.models import UserProfile


class Cart(models.Model):
    user = models.OneToOneField(
        UserProfile,
        on_delete=models.CASCADE,
        related_name='cart'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username}'s cart"

    @property
    def total_price(self):
        return sum(item.total_price for item in self.items.all())


class CartItem(models.Model):
    cart = models.ForeignKey(
        Cart,
        on_delete=models.CASCADE,
        related_name='items'
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )

    quantity = models.PositiveIntegerField(
        default=1
    )

    class Meta:
        """unique_together = ('cart', 'product')"""
        constraints = [
            models.UniqueConstraint(fields=['cart', 'product'], name='unique_cart_product'),
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name='cartitem_quantity_gte_1',
            ),
        ]

    def __str__(self):
        return f"{self.product.name if self.product else 'Deleted product'} x {self.quantity}"

    @property
    def total_price(self):
        return (self.product.price * self.quantity
                if self.product and self.product.is_available else Decimal("0.00"))
