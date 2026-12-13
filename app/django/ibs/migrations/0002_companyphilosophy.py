from django.db import migrations, models
import ibs.models


def seed_default_philosophy(apps, schema_editor):
    CompanyPhilosophy = apps.get_model('ibs', 'CompanyPhilosophy')
    if not CompanyPhilosophy.objects.exists():
        CompanyPhilosophy.objects.create(
            core_values=ibs.models.default_core_values(),
            is_active=True,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('ibs', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='CompanyPhilosophy',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('purpose_label', models.CharField(default='PURPOSE', max_length=50, verbose_name='목적 영문 라벨')),
                ('purpose_title', models.CharField(default='목적', max_length=50, verbose_name='목적 제목')),
                ('purpose_lead', models.TextField(default='우리는 삶을 깊이 이해하고,\n사람이 머물고 일하고 쉬는 모든 순간에\n감성과 품격을 담은 공간으로,', verbose_name='목적 리드 문구')),
                ('purpose_headline', models.CharField(default='사람과 도시의 가치를 높인다.', max_length=200, verbose_name='목적 핵심 문구')),
                ('mission_label', models.CharField(default='MISSION 2035', max_length=50, verbose_name='사명 영문 라벨')),
                ('mission_title', models.CharField(default='사명 (BHAG)', max_length=50, verbose_name='사명 제목')),
                ('mission_badge', models.CharField(default='목표', max_length=30, verbose_name='사명 배지')),
                ('mission_headline', models.TextField(default='2035년,\n고객과 파트너가\n가장 먼저 찾는 이름이 된다.', verbose_name='사명 핵심 문구')),
                ('values_label', models.CharField(default='CORE VALUES', max_length=50, verbose_name='가치관 영문 라벨')),
                ('values_title', models.CharField(default='5대 핵심 가치관', max_length=50, verbose_name='가치관 제목')),
                ('core_values', models.JSONField(default=ibs.models.default_core_values, verbose_name='핵심 가치관 목록')),
                ('highlighted_value_no', models.CharField(blank=True, default='', help_text='비워두면 날짜 기준 자동 로테이션, 입력 시(예: 02) 이달의 핵심가치로 고정 강조', max_length=10, verbose_name='이달의 강조 가치관 번호')),
                ('is_active', models.BooleanField(default=True, verbose_name='활성 여부')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='수정일시')),
            ],
            options={
                'verbose_name': '기업 철학 및 핵심 가치관',
                'verbose_name_plural': '기업 철학 및 핵심 가치관',
                'ordering': ['-is_active', '-updated_at', '-id'],
            },
        ),
        migrations.RunPython(seed_default_philosophy, migrations.RunPython.noop),
    ]
