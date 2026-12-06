from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('stationery_sales', '0003_partsaleunit'),
    ]

    operations = [
        migrations.AddField(
            model_name='partsaleunit',
            name='price',
            field=models.DecimalField(blank=True, decimal_places=5, max_digits=15, null=True),
        ),
    ]
