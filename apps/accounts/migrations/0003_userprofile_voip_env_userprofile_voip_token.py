from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_userprofile_device_platform_userprofile_fcm_token"),
    ]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="voip_env",
            field=models.CharField(blank=True, default="", max_length=20),
        ),
        migrations.AddField(
            model_name="userprofile",
            name="voip_token",
            field=models.CharField(blank=True, default="", max_length=512),
        ),
    ]
