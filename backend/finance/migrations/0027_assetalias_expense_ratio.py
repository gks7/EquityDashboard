"""TER of the fixed income ETFs, so the dashboard can show yield net of the ETF's own fee.

Public fund facts only (issuer / justETF pages, Dec 2026). Fills a blank value and never
overwrites one edited in the Django admin.
"""
from django.db import migrations, models

TER = {
    'HYCB': 0.20,   # iShares Broad USD High Yield Corp Bond (Acc)
    'IHYA': 0.50,   # iShares USD High Yield Corp Bond (Acc)
    'HYLA': 0.50,   # iShares Global High Yield Corp Bond (Acc)
    'SDHA': 0.45,   # iShares USD Short Duration High Yield Corp Bond (Acc)
    'HYGU': 0.55,   # iShares EUR High Yield Corp Bond, USD hedged (Acc)
    'STYC': 0.55,   # PIMCO US Short-Term High Yield Corp Bond (Acc)
    'COCB': 0.39,   # WisdomTree AT1 CoCo Bond USD (Acc)
}


def seed(apps, schema_editor):
    AssetAlias = apps.get_model('finance', 'AssetAlias')
    for asset_id, ter in TER.items():
        AssetAlias.objects.filter(asset_id=asset_id, expense_ratio__isnull=True).update(expense_ratio=ter)


class Migration(migrations.Migration):

    dependencies = [
        ('finance', '0026_assetalias_auto_created'),
    ]

    operations = [
        migrations.AddField(
            model_name='assetalias',
            name='expense_ratio',
            field=models.FloatField(
                blank=True, null=True,
                help_text='ETF total expense ratio (TER), in % a year: 0.45 means 0.45%. '
                          'Subtracted from the yield to show the net yield. Leave blank for bonds.'),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
