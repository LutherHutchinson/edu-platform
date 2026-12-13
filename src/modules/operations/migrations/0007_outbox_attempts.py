from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("operations", "0006_delivered_grants")]
    operations = [
        migrations.AddField(
            model_name="outboxmessage",
            name="attempts",
            field=models.PositiveIntegerField(db_default=0),
        ),
    ]
