from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0030_buyer_customisation'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='receiver_phone',
            field=models.CharField(blank=True, default='', max_length=10),
        ),
    ]
