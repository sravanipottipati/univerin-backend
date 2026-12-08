from django.db import migrations


def seed(apps, schema_editor):
    from vendors.food_category_seed import FOOD_CATEGORY_SEED
    FoodCategory = apps.get_model('vendors', 'FoodCategory')
    FoodSubcategory = apps.get_model('vendors', 'FoodSubcategory')
    for business_type, categories in FOOD_CATEGORY_SEED.items():
        if FoodCategory.objects.filter(business_type=business_type).exists():
            continue
        for i, (name, subs) in enumerate(categories):
            cat = FoodCategory.objects.create(business_type=business_type, name=name, sort_order=i)
            FoodSubcategory.objects.bulk_create([
                FoodSubcategory(category=cat, name=s, sort_order=j) for j, s in enumerate(subs)
            ])


class Migration(migrations.Migration):
    dependencies = [('vendors', '0034_food_category_master')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
