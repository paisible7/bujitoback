# Generated manually — video support for advertisements

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ads', '0007_alter_advertisement_screens'),
    ]

    operations = [
        migrations.AlterField(
            model_name='advertisement',
            name='image',
            field=models.ImageField(
                blank=True,
                null=True,
                upload_to='ads/%Y/%m/',
                verbose_name='Image',
            ),
        ),
        migrations.AddField(
            model_name='advertisement',
            name='video',
            field=models.FileField(
                blank=True,
                help_text='MP4 / WebM — affiché dans le même cadre que les images',
                null=True,
                upload_to='ads/videos/%Y/%m/',
                verbose_name='Vidéo',
            ),
        ),
    ]
