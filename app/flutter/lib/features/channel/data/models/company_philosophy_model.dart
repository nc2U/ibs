class CoreValueModel {
  final String no;
  final String en;
  final String? sub;
  final String title;
  final String copy;
  final String desc;
  final String? quote;

  const CoreValueModel({
    required this.no,
    required this.en,
    this.sub,
    required this.title,
    required this.copy,
    required this.desc,
    this.quote,
  });

  factory CoreValueModel.fromJson(Map<String, dynamic> json) {
    return CoreValueModel(
      no: json['no']?.toString() ?? '',
      en: json['en']?.toString() ?? '',
      sub: json['sub']?.toString(),
      title: json['title']?.toString() ?? '',
      copy: json['copy']?.toString() ?? '',
      desc: json['desc']?.toString() ?? '',
      quote: json['quote']?.toString(),
    );
  }
}

class CompanyPhilosophyModel {
  final int? pk;
  final String purposeLabel;
  final String purposeTitle;
  final String purposeLead;
  final String purposeHeadline;
  final String missionLabel;
  final String missionTitle;
  final String missionBadge;
  final String missionHeadline;
  final String valuesLabel;
  final String valuesTitle;
  final List<CoreValueModel> coreValues;
  final String highlightedValueNo;

  const CompanyPhilosophyModel({
    this.pk,
    required this.purposeLabel,
    required this.purposeTitle,
    required this.purposeLead,
    required this.purposeHeadline,
    required this.missionLabel,
    required this.missionTitle,
    required this.missionBadge,
    required this.missionHeadline,
    required this.valuesLabel,
    required this.valuesTitle,
    required this.coreValues,
    this.highlightedValueNo = '',
  });

  factory CompanyPhilosophyModel.fromJson(Map<String, dynamic> json) {
    final rawValues = json['core_values'];
    final parsedValues = rawValues is List
        ? rawValues
            .whereType<Map<String, dynamic>>()
            .map(CoreValueModel.fromJson)
            .where((v) => v.no.isNotEmpty && v.title.isNotEmpty)
            .toList()
        : <CoreValueModel>[];

    return CompanyPhilosophyModel(
      pk: json['pk'] as int?,
      purposeLabel: _strOr(json['purpose_label'], kDefaultCompanyPhilosophy.purposeLabel),
      purposeTitle: _strOr(json['purpose_title'], kDefaultCompanyPhilosophy.purposeTitle),
      purposeLead: _strOr(json['purpose_lead'], kDefaultCompanyPhilosophy.purposeLead),
      purposeHeadline: _strOr(json['purpose_headline'], kDefaultCompanyPhilosophy.purposeHeadline),
      missionLabel: _strOr(json['mission_label'], kDefaultCompanyPhilosophy.missionLabel),
      missionTitle: _strOr(json['mission_title'], kDefaultCompanyPhilosophy.missionTitle),
      missionBadge: _strOr(json['mission_badge'], kDefaultCompanyPhilosophy.missionBadge),
      missionHeadline: _strOr(json['mission_headline'], kDefaultCompanyPhilosophy.missionHeadline),
      valuesLabel: _strOr(json['values_label'], kDefaultCompanyPhilosophy.valuesLabel),
      valuesTitle: _strOr(json['values_title'], kDefaultCompanyPhilosophy.valuesTitle),
      coreValues: parsedValues.isNotEmpty ? parsedValues : kDefaultCompanyPhilosophy.coreValues,
      highlightedValueNo: json['highlighted_value_no']?.toString().trim() ?? '',
    );
  }

  /// 날짜 기준 또는 고정 강조 핵심가치 반환
  ({CoreValueModel item, bool isPinned, String badge}) featuredCoreValue([DateTime? now]) {
    final list = coreValues.isNotEmpty ? coreValues : kDefaultCompanyPhilosophy.coreValues;
    final pinnedNo = highlightedValueNo.trim();
    if (pinnedNo.isNotEmpty) {
      final pinned = list.where((v) => v.no == pinnedNo).firstOrNull;
      if (pinned != null) {
        return (item: pinned, isPinned: true, badge: '이달의 핵심가치');
      }
    }
    final idx = dailyCoreValueIndex(list.length, now);
    return (item: list[idx], isPinned: false, badge: '오늘의 핵심가치');
  }
}

String _strOr(dynamic v, String fallback) {
  final s = v?.toString();
  return (s != null && s.trim().isNotEmpty) ? s : fallback;
}

int dailyCoreValueIndex(int total, [DateTime? now]) {
  if (total <= 0) return 0;
  final d = now ?? DateTime.now();
  final utcDay = DateTime.utc(d.year, d.month, d.day);
  final utcJan1 = DateTime.utc(d.year, 1, 1);
  return utcDay.difference(utcJan1).inDays % total;
}

const CompanyPhilosophyModel kDefaultCompanyPhilosophy = CompanyPhilosophyModel(
  purposeLabel: 'PURPOSE',
  purposeTitle: '목적',
  purposeLead:
      '우리는 삶을 깊이 이해하고,\n사람이 머물고 일하고 쉬는 모든 순간에\n감성과 품격을 담은 공간으로,',
  purposeHeadline: '사람과 도시의 가치를 높인다.',
  missionLabel: 'MISSION 2035',
  missionTitle: '사명 (BHAG)',
  missionBadge: '목표',
  missionHeadline: '2035년,\n고객과 파트너가\n가장 먼저 찾는 이름이 된다.',
  valuesLabel: 'CORE VALUES',
  valuesTitle: '5대 핵심 가치관',
  coreValues: [
    CoreValueModel(
      no: '01',
      en: 'RESPECT',
      sub: 'Human Experience First',
      title: '존중',
      copy: '인간의 삶이 모든 판단의 기준이다.',
      desc:
          '공간은 삶을 담는 그릇이다. \n우리는 설계의 첫 줄부터 입주 후 일상까지, \n고객, 파트너, 구성원의 경험과 존엄을 모든 결정의 출발점으로 삼는다.',
    ),
    CoreValueModel(
      no: '02',
      en: 'INNOVATION',
      sub: 'Challenge & Innovation',
      title: '혁신',
      copy: '우리는 익숙한 기준에 끊임없이 질문한다.',
      desc:
          '좋은 공간은 시대마다 다시 정의되어야 한다. \n공간뿐 아니라, 일하는 방식과 의사결정 과정도 고객에게 전달되는 가치다.\n\n우리는 공간과 일하는 방식을 지속적으로 검토하며, 더 나은 기준을 직접 만든다.',
      quote: '더 나은 방식으로 일하는 조직이 더 좋은 공간을 만든다.',
    ),
    CoreValueModel(
      no: '03',
      en: 'LEGACY',
      sub: 'Legacy & Sustainability',
      title: '미래가치',
      copy: '우리는 오늘을 짓지만, 내일을 생각한다.',
      desc:
          '완공은 끝이 아니라 시작이다. \n우리는 시간이 흘러도 다음 세대에게 가치 있는 커뮤니티와 도시를 남긴다. \n눈앞의 성과보다 시간이 증명하는 가치를 택한다.',
    ),
    CoreValueModel(
      no: '04',
      en: 'TRUST',
      sub: 'Trust & Accountability',
      title: '신뢰',
      copy: '신뢰는 말이 아니라 결과로 증명된다.',
      desc:
          '우리는 계약서의 문장 하나, 준공일 하루도 가볍게 여기지 않는다. \n고객과 사회에 한 약속은 어떤 상황에서도 끝까지 책임지고 이행한다.',
    ),
    CoreValueModel(
      no: '05',
      en: 'EXCELLENCE',
      sub: 'Design Excellence',
      title: '품격',
      copy: '아름다움은 선택이 아니라 기준이다.',
      desc:
          '기능을 갖추는 것은 최소한이다. \n우리는 설계, 시공, 디테일의 모든 과정에서 타협하지 않는 원칙을 적용한다. \n설명하지 않아도 차이가 느껴지는 수준을 완성도의 척도로 삼는다.',
    ),
  ],
);
