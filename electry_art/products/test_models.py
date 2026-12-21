from django.test import TestCase
from electry_art.products.models import ProductMaterial
from django.utils.translation import override


class ProductMaterialTests(TestCase):

    def test_01_create_material(self):
        material = ProductMaterial.objects.create(
            name="Pine",
            name_en="Pine",
            name_bg="Бор",
        )
        print("Test 01:", ProductMaterial.objects.count())
        self.assertIsNotNone(material.pk)
        self.assertEqual(material.name_en, "Pine")
        self.assertEqual(material.name_bg, "Бор")
        self.assertEqual(ProductMaterial.objects.count(), 1)

    def test_02_count_materials(self):
        count = ProductMaterial.objects.count()
        print("Test 02:", count)
        self.assertEqual(count, 0)

    def test_03_read_material(self):
        material = ProductMaterial.objects.create(
            name="Oak",
            name_en="Oak",
            name_bg="Дъб",
        )
        saved_material = ProductMaterial.objects.get(pk=material.pk)
        self.assertEqual(material.pk, saved_material.pk)
        self.assertEqual(saved_material.name_en, "Oak")
        self.assertEqual(saved_material.name_bg, "Дъб")

    def test_04_update_material(self):
        material = ProductMaterial.objects.create(
            name="Oak",
            name_en="Oak",
            name_bg="Дъб",
        )
        original_pk = material.pk
        material.name_en = "Walnut"
        material.name_bg = "Орех"
        material.save()
        saved_material = ProductMaterial.objects.get(pk=material.pk)
        self.assertEqual(saved_material.name_en, "Walnut")
        self.assertEqual(saved_material.name_bg, "Орех")
        self.assertEqual(saved_material.pk, original_pk)
        self.assertEqual(ProductMaterial.objects.count(), 1)

    def test_05_delete_material(self):
        material = ProductMaterial.objects.create(
            name="Oak",
            name_en="Oak",
            name_bg="Дъб",
        )
        original_pk = material.pk
        material.delete()
        self.assertEqual(ProductMaterial.objects.count(), 0)
        self.assertFalse(ProductMaterial.objects.filter(pk=original_pk).exists())

    def test_06_material_str(self):
        material = ProductMaterial.objects.create(
            name="Oak",
            name_en="Oak",
            name_bg="Дъб",
        )

        with override("en"):
            self.assertEqual(str(material), "Oak")

        with override("bg"):
            self.assertEqual(str(material), "Дъб")