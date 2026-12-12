from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("reviews", "0003_reviewreport_tutorreviewreport"),
    ]

    operations = [
        migrations.AddField(
            model_name="reviewreport",
            name="reason",
            field=models.CharField(blank=True, max_length=32),
        ),
        migrations.AddField(
            model_name="tutorreviewreport",
            name="reason",
            field=models.CharField(blank=True, max_length=32),
        ),
    ]
