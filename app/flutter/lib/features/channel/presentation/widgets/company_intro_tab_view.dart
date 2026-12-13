import 'package:material_ui/material_ui.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import '../../../../core/theme/app_colors_extension.dart';
import '../../data/models/company_philosophy_model.dart';
import '../../providers/company_philosophy_provider.dart';

/// 회사 소개 / 기업 철학 / 핵심 가치관 / 조직도 / 사내규정
/// ── 하이엔드 럭셔리 브랜드 캠페인 & 모던 에디토리얼 레이아웃
class CompanyIntroTabView extends ConsumerStatefulWidget {
  const CompanyIntroTabView({super.key});

  @override
  ConsumerState<CompanyIntroTabView> createState() =>
      _CompanyIntroTabViewState();
}

class _CompanyIntroTabViewState extends ConsumerState<CompanyIntroTabView> {
  @override
  Widget build(BuildContext context) {
    final philosophy = ref.watch(activeCompanyPhilosophyProvider);
    final featured = philosophy.featuredCoreValue();

    return Scaffold(
      backgroundColor: context.colors.bgPrimary,
      body: SingleChildScrollView(
        padding: const EdgeInsets.symmetric(horizontal: 26, vertical: 36),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            // ── 🌟 HERO MANIFESTO (목적) ─────────────────────────────────
            _buildHeroManifesto(context, philosophy),
            const SizedBox(height: 52),

            // ── 🎯 BHAG 2035 (사명) ──────────────────────────────────────
            _buildMissionHero(context, philosophy),
            const SizedBox(height: 64),

            // ── 💎 5대 핵심 가치관 캠페인 ──────────────────────────────
            _buildCoreValuesCampaign(context, philosophy, featured),
            const SizedBox(height: 64),

            // ── 👥 조직도 & 부서 ────────────────────────────────────────
            _buildOrganizationSection(context),
            const SizedBox(height: 56),

            // ── 📜 사내 공식 규정집 ─────────────────────────────────────
            _buildRegulationsSection(context),
            const SizedBox(height: 48),
          ],
        ),
      ),
    );
  }

  // 🌟 [1] HERO MANIFESTO (목적 — 정통 철학 전문과 시각적 클라이맥스)
  Widget _buildHeroManifesto(
      BuildContext context, CompanyPhilosophyModel philosophy) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Container(
              width: 16,
              height: 2,
              color: context.colors.accentCorp,
            ),
            const SizedBox(width: 8),
            Text(
              philosophy.purposeLabel,
              style: TextStyle(
                fontSize: 10.5,
                fontWeight: FontWeight.w800,
                letterSpacing: 2.6,
                color: context.colors.accentCorp,
              ),
            ),
            const SizedBox(width: 8),
            Text(
              '·  ${philosophy.purposeTitle}',
              style: TextStyle(
                fontSize: 13.5,
                fontWeight: FontWeight.w800,
                letterSpacing: -0.3,
                color: context.colors.textPrimary,
              ),
            ),
          ],
        ),
        const SizedBox(height: 20),
        Text(
          philosophy.purposeLead,
          style: TextStyle(
            fontSize: 14,
            fontWeight: FontWeight.w400,
            height: 1.75,
            letterSpacing: -0.3,
            color: context.colors.textSecond,
          ),
        ),
        const SizedBox(height: 10),
        Text(
          philosophy.purposeHeadline,
          style: TextStyle(
            fontSize: 18,
            fontWeight: FontWeight.w800,
            letterSpacing: -0.6,
            height: 1.8,
            color: context.colors.textPrimary,
          ),
        ),
      ],
    );
  }

  // 🎯 [2] BHAG 2035 (사명 — 강렬한 볼드 광고 카피)
  Widget _buildMissionHero(
      BuildContext context, CompanyPhilosophyModel philosophy) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 22, vertical: 22),
      decoration: BoxDecoration(
        color: context.colors.bgCard,
        borderRadius: BorderRadius.zero,
        border: Border.all(
          color: context.colors.border.withAlpha(120),
          width: 0.8,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Text(
                philosophy.missionLabel,
                style: TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w800,
                  letterSpacing: 2.4,
                  color: context.colors.accentCorp,
                ),
              ),
              const SizedBox(width: 8),
              Text(
                '·  ${philosophy.missionTitle}',
                style: TextStyle(
                  fontSize: 13,
                  fontWeight: FontWeight.w800,
                  letterSpacing: -0.3,
                  color: context.colors.textPrimary,
                ),
              ),
              const Spacer(),
              Text(
                philosophy.missionBadge,
                style: TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w700,
                  letterSpacing: 1.2,
                  color: context.colors.textDisabled,
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          Text(
            philosophy.missionHeadline,
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w800,
              height: 1.45,
              letterSpacing: -0.5,
              color: context.colors.textPrimary,
            ),
          ),
        ],
      ),
    );
  }

  // 💎 [3] 5대 핵심 가치관 (광고 캠페인 에디토리얼 모노그래프)
  Widget _buildCoreValuesCampaign(
    BuildContext context,
    CompanyPhilosophyModel philosophy,
    ({CoreValueModel item, bool isPinned, String badge}) featured,
  ) {
    final values = philosophy.coreValues;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Container(
              width: 16,
              height: 2,
              color: context.colors.accentCorp,
            ),
            const SizedBox(width: 8),
            Text(
              philosophy.valuesLabel,
              style: TextStyle(
                fontSize: 10.5,
                fontWeight: FontWeight.w800,
                letterSpacing: 2.6,
                color: context.colors.accentCorp,
              ),
            ),
            const SizedBox(width: 8),
            Text(
              '·  ${philosophy.valuesTitle}',
              style: TextStyle(
                fontSize: 13.5,
                fontWeight: FontWeight.w800,
                letterSpacing: -0.3,
                color: context.colors.textPrimary,
              ),
            ),
          ],
        ),
        const SizedBox(height: 28),
        ...List.generate(values.length, (idx) {
          final v = values[idx];
          final isLast = idx == values.length - 1;
          final quote = v.quote;
          final isFeatured = v.no == featured.item.no;

          return Padding(
            padding: const EdgeInsets.only(bottom: 40),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                // 1. 넘버링 & 한글 핵심 가치 키워드 & 대문자 영문 서브 슬로건 (01   존중  ·  HUMAN EXPERIENCE FIRST)
                Row(
                  crossAxisAlignment: CrossAxisAlignment.center,
                  children: [
                    Text(
                      v.no,
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: FontWeight.w800,
                        letterSpacing: 1.0,
                        color: context.colors.accentCorp,
                      ),
                    ),
                    const SizedBox(width: 14),
                    Text(
                      v.title,
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: FontWeight.w800,
                        letterSpacing: -0.3,
                        color: context.colors.textPrimary,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: Text(
                        '·  ${(v.sub ?? v.en).toUpperCase()}',
                        style: TextStyle(
                          fontSize: 12.5,
                          fontWeight: FontWeight.w600,
                          letterSpacing: 0.8,
                          color: context.colors.textMuted,
                        ),
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                    if (isFeatured) ...[
                      const SizedBox(width: 8),
                      Container(
                        padding: const EdgeInsets.symmetric(
                            horizontal: 7, vertical: 2),
                        decoration: BoxDecoration(
                          color: context.colors.accentCorp.withAlpha(22),
                          border: Border.all(
                            color: context.colors.accentCorp.withAlpha(110),
                            width: 0.7,
                          ),
                        ),
                        child: Text(
                          featured.isPinned ? '이달의 가치' : '오늘의 가치',
                          style: TextStyle(
                            fontSize: 10,
                            fontWeight: FontWeight.w700,
                            color: context.colors.accentCorp,
                          ),
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 12),

                // 2. 대담한 브랜드 헤드 카피 (Hero Headline)
                Text(
                  v.copy,
                  style: TextStyle(
                    fontSize: 16,
                    fontWeight: FontWeight.w800,
                    height: 1.4,
                    letterSpacing: -0.4,
                    color: context.colors.textPrimary,
                  ),
                ),
                const SizedBox(height: 10),

                // 3. 정제된 서브 카피 본문
                Text(
                  v.desc,
                  style: TextStyle(
                    fontSize: 13,
                    fontWeight: FontWeight.w400,
                    height: 1.7,
                    letterSpacing: -0.15,
                    color: context.colors.textSecond,
                  ),
                ),

                // 4. 인용구 풀쿼트 (Pull-Quote)
                if (quote != null && quote.trim().isNotEmpty) ...[
                  const SizedBox(height: 14),
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.symmetric(
                        horizontal: 14, vertical: 10),
                    decoration: BoxDecoration(
                      color: context.colors.bgCard,
                      borderRadius: BorderRadius.zero,
                      border: Border(
                        left: BorderSide(
                          color: context.colors.accentCorp,
                          width: 2.0,
                        ),
                      ),
                    ),
                    child: Text(
                      '“$quote”',
                      style: TextStyle(
                        fontSize: 12,
                        color: context.colors.textSecond,
                        fontStyle: FontStyle.italic,
                        height: 1.45,
                      ),
                    ),
                  ),
                ],

                if (!isLast) ...[
                  const SizedBox(height: 36),
                  Divider(
                    color: context.colors.border.withAlpha(80),
                    height: 1,
                  ),
                ],
              ],
            ),
          );
        }),
      ],
    );
  }

  // 👥 [4] 조직도 및 부서
  Widget _buildOrganizationSection(BuildContext context) {
    final depts = [
      {'name': '대표이사실', 'role': '총괄 경영 및 미래 전략 지휘', 'badge': '경영총괄'},
      {'name': '사업개발본부', 'role': '신규 사업지 발굴 및 시행 인허가', 'badge': '기획/전략'},
      {'name': '사업운영본부', 'role': '프로젝트, PMO, 운영·데이터·지원 총괄', 'badge': '시행/운영'},
      {'name': '분양·마케팅팀', 'role': '분양 계약, 고객·상품·프로세스 관리', 'badge': '영업/전략'},
      {'name': '경영지원팀', 'role': '자금, 세무회계, 인사·총무, IT지원', 'badge': '본사관리'},
    ];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Container(
              width: 16,
              height: 2,
              color: context.colors.accentCorp,
            ),
            const SizedBox(width: 8),
            Text(
              'ORGANIZATION',
              style: TextStyle(
                fontSize: 10.5,
                fontWeight: FontWeight.w800,
                letterSpacing: 2.6,
                color: context.colors.accentCorp,
              ),
            ),
            const SizedBox(width: 8),
            Text(
              '·  조직도 및 부서',
              style: TextStyle(
                fontSize: 13.5,
                fontWeight: FontWeight.w800,
                letterSpacing: -0.3,
                color: context.colors.textPrimary,
              ),
            ),
          ],
        ),
        const SizedBox(height: 18),
        Container(
          decoration: BoxDecoration(
            color: context.colors.bgCard,
            borderRadius: BorderRadius.zero,
            border: Border.all(
              color: context.colors.border.withAlpha(120),
              width: 0.8,
            ),
          ),
          child: Column(
            children: List.generate(depts.length, (idx) {
              final d = depts[idx];
              final isLast = idx == depts.length - 1;

              return Column(
                children: [
                  Padding(
                    padding: const EdgeInsets.symmetric(
                        horizontal: 18, vertical: 14),
                    child: Row(
                      children: [
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                d['name']!,
                                style: TextStyle(
                                  fontSize: 13.5,
                                  fontWeight: FontWeight.w600,
                                  letterSpacing: -0.2,
                                  color: context.colors.textPrimary,
                                ),
                              ),
                              const SizedBox(height: 2),
                              Text(
                                d['role']!,
                                style: TextStyle(
                                  fontSize: 11.5,
                                  color: context.colors.textMuted,
                                ),
                              ),
                            ],
                          ),
                        ),
                        Container(
                          padding: const EdgeInsets.symmetric(
                              horizontal: 8, vertical: 3),
                          decoration: BoxDecoration(
                            color: context.colors.bgSurface,
                            borderRadius: BorderRadius.zero,
                            border: Border.all(
                                color: context.colors.border, width: 0.6),
                          ),
                          child: Text(
                            d['badge']!,
                            style: TextStyle(
                              fontSize: 10.5,
                              fontWeight: FontWeight.w600,
                              color: context.colors.textSecond,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                  if (!isLast)
                    Divider(
                      color: context.colors.border.withAlpha(80),
                      height: 1,
                    ),
                ],
              );
            }),
          ),
        ),
      ],
    );
  }

  // 📜 [5] 사내 공식 규정집
  Widget _buildRegulationsSection(BuildContext context) {
    final rules = [
      {'title': '취업규칙 및 복무규정', 'date': '2026.01.01 개정', 'ver': 'v3.2'},
      {'title': '인사관리 및 평가 지침', 'date': '2025.12.15 개정', 'ver': 'v2.1'},
      {'title': '여비교통비 및 경비정산 규정', 'date': '2026.02.01 개정', 'ver': 'v4.0'},
      {'title': '경조사 및 복리후생 지원 기준', 'date': '2025.07.01 개정', 'ver': 'v2.0'},
      {'title': '정보보안 및 영업비밀 관리수칙', 'date': '2026.03.10 개정', 'ver': 'v1.5'},
    ];

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Row(
          children: [
            Container(
              width: 16,
              height: 2,
              color: context.colors.accentCorp,
            ),
            const SizedBox(width: 8),
            Text(
              'REGULATIONS',
              style: TextStyle(
                fontSize: 10.5,
                fontWeight: FontWeight.w800,
                letterSpacing: 2.6,
                color: context.colors.accentCorp,
              ),
            ),
            const SizedBox(width: 8),
            Text(
              '·  사내 공식 규정집',
              style: TextStyle(
                fontSize: 13.5,
                fontWeight: FontWeight.w800,
                letterSpacing: -0.3,
                color: context.colors.textPrimary,
              ),
            ),
          ],
        ),
        const SizedBox(height: 18),
        Material(
          color: context.colors.bgCard,
          child: Container(
            decoration: BoxDecoration(
              borderRadius: BorderRadius.zero,
              border: Border.all(
                color: context.colors.border.withAlpha(120),
                width: 0.8,
              ),
            ),
            child: Column(
              children: List.generate(rules.length, (idx) {
                final r = rules[idx];
                final isLast = idx == rules.length - 1;

                return Column(
                  children: [
                    ListTile(
                      contentPadding:
                          const EdgeInsets.symmetric(horizontal: 18, vertical: 2),
                      title: Text(
                        r['title']!,
                        style: TextStyle(
                          fontSize: 13.5,
                          fontWeight: FontWeight.w500,
                          letterSpacing: -0.2,
                          color: context.colors.textPrimary,
                        ),
                      ),
                      subtitle: Text(
                        '${r['date']} · ${r['ver']}',
                        style: TextStyle(
                          fontSize: 11,
                          color: context.colors.textMuted,
                        ),
                      ),
                      trailing: const Icon(Icons.chevron_right_rounded,
                          size: 18, color: Colors.grey),
                      onTap: () {
                        ScaffoldMessenger.of(context).showSnackBar(
                          SnackBar(
                            content:
                                Text('${r['title']} 규정 문서를 불러옵니다 (공용문서 연동)'),
                            duration: const Duration(seconds: 1),
                          ),
                        );
                      },
                    ),
                    if (!isLast)
                      Divider(
                        color: context.colors.border.withAlpha(80),
                        height: 1,
                      ),
                  ],
                );
              }),
            ),
          ),
        ),
      ],
    );
  }
}
