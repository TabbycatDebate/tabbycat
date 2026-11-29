from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('importer', '0001_initial'),
    ]

    operations = [
        migrations.RenameField(
            model_name='csvimportrun',
            old_name='id',
            new_name='draft_id',
        ),
        migrations.AlterField(
            model_name='csvimportrun',
            name='draft_id',
            field=models.UUIDField(editable=False, unique=True),
        ),
        migrations.AddField(
            model_name='csvimportrun',
            name='id',
            field=models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID'),
        ),
    ]
