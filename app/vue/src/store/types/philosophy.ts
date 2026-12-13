export interface CoreValueItem {
  no: string
  en: string
  sub?: string
  title: string
  copy: string
  desc: string
  quote?: string | null
}

export interface CompanyPhilosophy {
  pk: number | null
  purpose_label: string
  purpose_title: string
  purpose_lead: string
  purpose_headline: string
  mission_label: string
  mission_title: string
  mission_badge: string
  mission_headline: string
  values_label: string
  values_title: string
  core_values: CoreValueItem[]
  highlighted_value_no: string
  is_active: boolean
  updated_at: string | null
}

export const DEFAULT_COMPANY_PHILOSOPHY: CompanyPhilosophy = {
  pk: null,
  purpose_label: 'PURPOSE',
  purpose_title: '목적',
  purpose_lead:
    '우리는 삶을 깊이 이해하고,\n사람이 머물고 일하고 쉬는 모든 순간에\n감성과 품격을 담은 공간으로,',
  purpose_headline: '사람과 도시의 가치를 높인다.',
  mission_label: 'MISSION 2035',
  mission_title: '사명 (BHAG)',
  mission_badge: '목표',
  mission_headline: '2035년,\n고객과 파트너가\n가장 먼저 찾는 이름이 된다.',
  values_label: 'CORE VALUES',
  values_title: '5대 핵심 가치관',
  core_values: [
    {
      no: '01',
      en: 'RESPECT',
      sub: 'Human Experience First',
      title: '존중',
      copy: '인간의 삶이 모든 판단의 기준이다.',
      desc: '공간은 삶을 담는 그릇이다. \n우리는 설계의 첫 줄부터 입주 후 일상까지, \n고객, 파트너, 구성원의 경험과 존엄을 모든 결정의 출발점으로 삼는다.',
      quote: null,
    },
    {
      no: '02',
      en: 'INNOVATION',
      sub: 'Challenge & Innovation',
      title: '혁신',
      copy: '우리는 익숙한 기준에 끊임없이 질문한다.',
      desc: '좋은 공간은 시대마다 다시 정의되어야 한다. \n공간뿐 아니라, 일하는 방식과 의사결정 과정도 고객에게 전달되는 가치다.\n\n우리는 공간과 일하는 방식을 지속적으로 검토하며, 더 나은 기준을 직접 만든다.',
      quote: '더 나은 방식으로 일하는 조직이 더 좋은 공간을 만든다.',
    },
    {
      no: '03',
      en: 'LEGACY',
      sub: 'Legacy & Sustainability',
      title: '미래가치',
      copy: '우리는 오늘을 짓지만, 내일을 생각한다.',
      desc: '완공은 끝이 아니라 시작이다. \n우리는 시간이 흘러도 다음 세대에게 가치 있는 커뮤니티와 도시를 남긴다. \n눈앞의 성과보다 시간이 증명하는 가치를 택한다.',
      quote: null,
    },
    {
      no: '04',
      en: 'TRUST',
      sub: 'Trust & Accountability',
      title: '신뢰',
      copy: '신뢰는 말이 아니라 결과로 증명된다.',
      desc: '우리는 계약서의 문장 하나, 준공일 하루도 가볍게 여기지 않는다. \n고객과 사회에 한 약속은 어떤 상황에서도 끝까지 책임지고 이행한다.',
      quote: null,
    },
    {
      no: '05',
      en: 'EXCELLENCE',
      sub: 'Design Excellence',
      title: '품격',
      copy: '아름다움은 선택이 아니라 기준이다.',
      desc: '기능을 갖추는 것은 최소한이다. \n우리는 설계, 시공, 디테일의 모든 과정에서 타협하지 않는 원칙을 적용한다. \n설명하지 않아도 차이가 느껴지는 수준을 완성도의 척도로 삼는다.',
      quote: null,
    },
  ],
  highlighted_value_no: '',
  is_active: true,
  updated_at: null,
}

export const getDailyCoreValueIndex = (total: number, date: Date = new Date()): number => {
  if (total <= 0) return 0
  const utcDay = Date.UTC(date.getFullYear(), date.getMonth(), date.getDate())
  const utcJan1 = Date.UTC(date.getFullYear(), 0, 1)
  const dayOffset = Math.floor((utcDay - utcJan1) / 86_400_000)
  return ((dayOffset % total) + total) % total
}
