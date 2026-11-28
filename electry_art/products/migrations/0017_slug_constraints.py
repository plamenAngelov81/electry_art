from django.db import migrations, models
from django.db.models.functions import Lower, NullIf, Trim


class Migration(migrations.Migration):
    dependencies = [("products", "0016_stable_slugs_and_category_names")]
    operations = [
        migrations.AlterField(model_name="product", name="slug",
                              field=models.SlugField(max_length=255, unique=True, editable=False)),
        migrations.AlterField(model_name="producttype", name="slug",
                              field=models.SlugField(max_length=120, unique=True, editable=False)),
        migrations.AddConstraint(model_name="product", constraint=models.CheckConstraint(
            condition=models.Q(slug__regex=r"^[a-zA-Z0-9_-]+$"), name="product_slug_ascii")),
        migrations.AddConstraint(model_name="producttype", constraint=models.CheckConstraint(
            condition=models.Q(slug__regex=r"^[a-zA-Z0-9_-]+$"), name="product_type_slug_ascii")),
        migrations.AddConstraint(model_name="producttype", constraint=models.UniqueConstraint(
            NullIf(Lower(Trim("name_en")), models.Value("")), name="product_type_name_en_unique")),
        migrations.AddConstraint(model_name="producttype", constraint=models.UniqueConstraint(
            NullIf(Lower(Trim("name_bg")), models.Value("")), name="product_type_name_bg_unique")),
    ]
