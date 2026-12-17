from django.core.validators import MinLengthValidator, MinValueValidator
from django.conf import settings
from django.db import connections, models, router, transaction
from django.db.models.functions import Lower, NullIf, Trim
from django.utils.text import slugify
from django.utils.translation import gettext_lazy


def _slug_base(name, fallback, max_length):
    return (slugify(name or "", allow_unicode=False)[:max_length].rstrip("-_")
            or fallback)


def _slug_with_id(name, fallback, pk, max_length, separator="-"):
    suffix = f"{separator}{pk}"
    return _slug_base(name, fallback, max_length - len(suffix)) + suffix


def _reserve_pk(instance, using):
    # PostgreSQL sequences allocate distinct IDs even across concurrent inserts.
    if instance.pk is None:
        with connections[using].cursor() as cursor:
            cursor.execute("SELECT nextval(pg_get_serial_sequence(%s, %s))", [
                instance._meta.db_table, instance._meta.pk.column,
            ])
            instance.pk = cursor.fetchone()[0]


def _slug_name(instance):
    return instance.name_en or instance.name_bg or instance.__dict__.get("name") or ""


def _preserve_slug(instance, using):
    instance.slug = type(instance)._base_manager.using(using).values_list(
        "slug", flat=True
    ).get(pk=instance.pk)


class BaseModel(models.Model):
    product_image = models.ImageField(
        verbose_name=gettext_lazy("Product Image"),
        null=True,
        blank=True,
    )

    class Meta:
        abstract = True



class ProductTypeMaterialColor(models.Model):
    name = models.CharField(
        verbose_name=gettext_lazy("Name"),
        max_length=30,
        validators=[MinLengthValidator(3)],
        null=False,
        blank=False
    )

    class Meta:
        abstract = True

    def __str__(self):
        return self.name


class ProductType(ProductTypeMaterialColor):
    slug = models.SlugField(max_length=120, unique=True, editable=False)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(slug__regex=r"^[a-zA-Z0-9_-]+$"),
                                   name="product_type_slug_ascii"),
            models.UniqueConstraint(NullIf(Lower(Trim("name_en")), models.Value("")),
                                    name="product_type_name_en_unique",
                                    violation_error_message=gettext_lazy(
                                        "A category with this English name already exists."
                                    )),
            models.UniqueConstraint(NullIf(Lower(Trim("name_bg")), models.Value("")),
                                    name="product_type_name_bg_unique",
                                    violation_error_message=gettext_lazy(
                                        "A category with this Bulgarian name already exists."
                                    )),
        ]

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = using
        if not self._state.adding:
            _preserve_slug(self, using)
            return super().save(*args, **kwargs)

        with transaction.atomic(using=using):
            # Serialize category slug allocation, including normalized-name collisions.
            with connections[using].cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s, %s)", [310031, 1])
            _reserve_pk(self, using)
            base = _slug_base(_slug_name(self), "type", 120)
            self.slug = base
            if type(self)._base_manager.using(using).filter(slug=base).exists():
                self.slug = _slug_with_id(_slug_name(self), "type", self.pk, 120, "--")
            kwargs["force_insert"] = True
            return super().save(*args, **kwargs)



class ProductMaterial(ProductTypeMaterialColor):
    pass


class ProductColor(ProductTypeMaterialColor):
    pass


class Product(BaseModel):
    name = models.CharField(
        max_length=300,
        verbose_name=gettext_lazy("Product Name"),
        validators=[MinLengthValidator(2)],
        null=True,
        blank=True
    )

    serial_number = models.CharField(
        max_length=20,
        verbose_name=gettext_lazy("Serial Number"),
        validators=[MinLengthValidator(5)],
        unique=True,
        null=False,
        blank=False
    )

    type = models.ForeignKey(
        ProductType,
        verbose_name=gettext_lazy("Type"),
        on_delete=models.PROTECT,
        null=False,
        blank=False
    )

    description = models.TextField(
        verbose_name=gettext_lazy("Description"),
        null=True,
        blank=True
    )

    material = models.ForeignKey(
        ProductMaterial,
        verbose_name=gettext_lazy("Material"),
        on_delete=models.PROTECT,
        null=False,
        blank=False
    )

    color = models.ForeignKey(
        ProductColor,
        verbose_name=gettext_lazy("Color"),
        on_delete=models.PROTECT,
        null=False,
        blank=False
    )

    size = models.CharField(
        max_length=30,
        verbose_name=gettext_lazy("Size"),
        validators=[MinLengthValidator(5)],
        null=False,
        blank=False
    )

    weight = models.DecimalField(
        verbose_name=gettext_lazy("Weight (kg)"),
        validators=[MinValueValidator(0.001)],
        max_digits=8,
        decimal_places=3,
        null=False,
        blank=False
    )

    price = models.DecimalField(
        verbose_name=gettext_lazy("Price (EUR)"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
        null=False,
        blank=False
    )

    date_created = models.DateTimeField(
        auto_now_add=True
    )

    updated_on = models.DateTimeField(
        auto_now=True
    )

    is_available = models.BooleanField(
        verbose_name=gettext_lazy("Is Available"),
        null=False,
        blank=False,
        default=True
    )

    url_link = models.URLField(
        verbose_name=gettext_lazy("URL Link"),
        null=True,
        blank=True,
    )

    slug = models.SlugField(max_length=255, unique=True, editable=False)

    product_image = models.ImageField(
        verbose_name=gettext_lazy("Product Image"),
        null=False,
        blank=False,
    )

    class Meta:
        verbose_name_plural = 'Products'
        ordering = ['-date_created']
        constraints = [
            models.CheckConstraint(condition=models.Q(slug__regex=r"^[a-zA-Z0-9_-]+$"),
                                   name="product_slug_ascii"),
            models.CheckConstraint(
                condition=~models.Q(product_image=""),
                name="product_image_not_empty",
            ),
        ]

    @property
    def like_count(self):
        return self.likes.count()

    def save(self, *args, **kwargs):
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        kwargs["using"] = using
        if self._state.adding:
            _reserve_pk(self, using)
            self.slug = _slug_with_id(_slug_name(self), "product", self.pk, 255)
            kwargs["force_insert"] = True
        else:
            _preserve_slug(self, using)
        return super().save(*args, **kwargs)

    def is_liked_by(self, user):
        return self.likes.filter(user=user).exists()

    def __str__(self):
        return self.serial_number


class ProductPhoto(BaseModel):
    photo_name = models.CharField(
        verbose_name=gettext_lazy("Photo Name"),
        max_length=30,
        null=False,
        blank=False,
        validators=[MinLengthValidator(3)]
    )

    product = models.ForeignKey(
        Product,
        verbose_name=gettext_lazy("Product"),
        on_delete=models.CASCADE,
        null=False,
        blank=False
    )

    class Meta:
        ordering = ['-pk']


class Like(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='likes'
    )

    product = models.ForeignKey(
        'Product',
        on_delete=models.CASCADE,
        related_name='likes'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'product')

    def __str__(self):
        return f"{self.user.username} likes {self.product.name}"
