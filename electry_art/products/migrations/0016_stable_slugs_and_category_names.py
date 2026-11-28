from django.db import migrations
from django.utils.text import slugify


def base_slug(name, fallback, limit):
    return slugify(name or "", allow_unicode=False)[:limit].rstrip("-_") or fallback


def with_id(name, fallback, pk, limit, separator="-"):
    suffix = f"{separator}{pk}"
    return base_slug(name, fallback, limit - len(suffix)) + suffix


def rebuild_slugs(apps, schema_editor):
    Product = apps.get_model("products", "Product")
    ProductType = apps.get_model("products", "ProductType")
    db = schema_editor.connection.alias
    # Old fields are nullable. Clear first to avoid transient unique collisions.
    for model in (Product, ProductType):
        model.objects.using(db).update(slug=None)
    for row in Product.objects.using(db).order_by("pk").iterator():
        name = row.name_en or row.name_bg or row.name
        Product.objects.using(db).filter(pk=row.pk).update(
            slug=with_id(name, "product", row.pk, 255))
    used = set()
    for row in ProductType.objects.using(db).order_by("pk").iterator():
        name = row.name_en or row.name_bg or row.name
        slug = base_slug(name, "type", 120)
        if slug in used:
            slug = with_id(name, "type", row.pk, 120, "--")
        counter = 2
        while slug in used:
            suffix = f"--{row.pk}-{counter}"
            slug = base_slug(name, "type", 120 - len(suffix)) + suffix
            counter += 1
        used.add(slug)
        ProductType.objects.using(db).filter(pk=row.pk).update(slug=slug)


class Migration(migrations.Migration):
    dependencies = [("products", "0015_alter_product_product_image_and_more")]
    operations = [
        # Intentionally irreversible: original development slugs are discarded.
        migrations.RunPython(rebuild_slugs),
    ]
