from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('parcels', '0029_order_origin'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='supplier_ordered_at',
            field=models.DateTimeField(
                blank=True,
                null=True,
                verbose_name='Commande validée chez le fournisseur le',
            ),
        ),
    ]
