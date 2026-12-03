from django.db import migrations, models
from django.utils.translation import gettext_lazy as _


def mark_existing_shop_intakes(apps, schema_editor):
    Order = apps.get_model('parcels', 'Order')
    Order.objects.filter(comment__startswith='Boutique #').update(
        origin='shop',
        quote_ready=False,
        total_amount=0,
    )


class Migration(migrations.Migration):

    dependencies = [
        ('parcels', '0028_add_public_uuid'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='origin',
            field=models.CharField(
                choices=[('bujito', _('Commande Bujito')), ('shop', _('Commande boutique'))],
                db_index=True,
                default='bujito',
                max_length=16,
                verbose_name=_('Origine'),
            ),
        ),
        migrations.RunPython(
            mark_existing_shop_intakes,
            migrations.RunPython.noop,
        ),
    ]
