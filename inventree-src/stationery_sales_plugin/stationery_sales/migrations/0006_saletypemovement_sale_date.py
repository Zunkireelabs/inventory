from django.db import migrations, models


class Migration(migrations.Migration):
    """Adds one nullable column. No data is changed (NULL = recorded day)."""

    dependencies = [
        ('stationery_sales', '0005_purchase_purchaseline'),
    ]

    operations = [
        migrations.AddField(
            model_name='saletypemovement',
            name='sale_date',
            field=models.DateField(blank=True, null=True),
        ),
    ]
