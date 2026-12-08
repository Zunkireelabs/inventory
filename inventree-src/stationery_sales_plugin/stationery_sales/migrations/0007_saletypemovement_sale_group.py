from django.db import migrations, models


class Migration(migrations.Migration):
    """Adds one nullable, indexed column. No data is changed (NULL = the row is
    its own sale), so older rows and reports behave exactly as before.
    """

    dependencies = [
        ('stationery_sales', '0006_saletypemovement_sale_date'),
    ]

    operations = [
        migrations.AddField(
            model_name='saletypemovement',
            name='sale_group',
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
    ]
