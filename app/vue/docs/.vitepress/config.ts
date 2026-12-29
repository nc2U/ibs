import { defineConfig } from 'vitepress'
import { withMermaid } from 'vitepress-plugin-mermaid'

export default withMermaid(
  defineConfig({
    lang: 'ko-KR',
    title: 'IBS',
    titleTemplate: 'IBS - Intelligent Build System',
    description: '부동산 개발관리 프로그램 매뉴얼',
    base: '/',
    head: [
      [
        'link',
        {
          rel: 'icon',
          href: '/favicon.ico',
        },
      ],
      [
        'link',
        {
          rel: 'shortcut icon',
          href: '/favicon.ico',
        },
      ],
      [
        'link',
        {
          rel: 'stylesheet',
          href: 'https://cdn.jsdelivr.net/npm/@mdi/font@latest/css/materialdesignicons.min.css',
        },
      ],
      [
        'style',
        {},
        `
        html:not(.dark) .dark-only,
        html.dark .light-only {
          display: none !important;
        }
        `,
      ],
    ],
    vite: {
      build: {
        target: 'ESNext',
      },
      esbuild: {
        target: 'ESNext',
      },
      optimizeDeps: {
        include: ['mermaid', 'dayjs'],
        esbuildOptions: {
          target: 'ESNext',
        },
      },
      ssr: {
        noExternal: ['mermaid', 'vitepress-plugin-mermaid', 'dayjs'],
      },
    },
    lastUpdated: true,
    markdown: {
      theme: 'material-theme-palenight',
      // theme: 'Shiki.IThemeRegistration',
      // lineNumbers: true,
    },
    themeConfig: {
      logo: {
        light:
          'https://raw.githubusercontent.com/nc2U/ibs/refs/heads/master/app/vue/docs/favicon.svg',
        dark: 'https://raw.githubusercontent.com/nc2U/ibs/refs/heads/master/app/vue/docs/favicon-dark-mode.svg',
      },
      siteTitle: 'IBS 워크스페이스',
      nav: [
        { text: '가이드', link: '/intro/getting-started' },
        {
          text: '관련 사이트',
          items: [
            { text: 'IBS', link: 'https://ibs.dyibs.com' },
            { text: '관리자 페이지', link: 'https://ibs.dyibs.com/admin/' },
          ],
        },
      ],
      sidebar: [
        {
          text: '소개',
          items: [
            { text: 'IBS란?', link: '/' },
            { text: '시작하기', link: '/intro/getting-started' },
            { text: '대시보드', link: '/intro/dashboard' },
            { text: '알림 및 Slack 연동', link: '/intro/notifications' },
          ],
        },
        {
          text: '업무관리 시스템',
          items: [
            {
              text: '공통 협업 도구',
              collapsed: true,
              items: [
                { text: '사내 메신저', link: '/work-manage/chat' },
                { text: '나의 할일 관리', link: '/work-manage/todo' },
                { text: '통합 검색', link: '/work-manage/search' },
              ],
            },
            {
              text: '업무 관리',
              collapsed: true,
              items: [
                { text: '워크스페이스', link: '/work-manage/workspace' },
                { text: '회의', link: '/work-manage/meeting' },
                { text: '업무실행내역', link: '/work-manage/activity' },
                { text: '로드맵', link: '/work-manage/roadmap' },
                { text: '업무', link: '/work-manage/issue' },
                { text: '캘린더', link: '/work-manage/calendar' },
                { text: '공지', link: '/work-manage/news' },
                { text: '문서', link: '/work-manage/docs' },
                { text: '게시판', link: '/work-manage/forum' },
                { text: '설정', link: '/work-manage/settings' },
              ],
            },
            {
              text: '설정 관리',
              collapsed: true,
              items: [
                { text: '워크스페이스 관리', link: '/work-setting/ws-manage' },
                { text: '사용자', link: '/work-setting/user' },
                { text: '역할 및 권한', link: '/work-setting/role-perm' },
                { text: '권한 및 공개 정책', link: '/work-setting/security-policy' },
              ],
            },
          ],
        },
        {
          text: '본사 관리 시스템',
          items: [
            { text: '본사 회계 관리', link: '/ledger/company' },
            {
              text: '인사 조직 관리',
              collapsed: true,
              items: [
                { text: '조직 체계 관리', link: '/hr-manage/organization' },
                { text: '직원 인사 관리', link: '/hr-manage/staff' },
                { text: '근태 휴가 관리', link: '/hr-manage/attendance' },
                { text: '인사 승진 평가', link: '/hr-manage/evaluation' },
              ],
            },
            {
              text: '전자 결재 관리',
              collapsed: true,
              items: [
                { text: '전자결재 개요', link: '/approval/' },
                {
                  text: '문서 기안 및 작성',
                  collapsed: true,
                  items: [
                    { text: '기안서 작성 및 상신', link: '/approval/draft' },
                    { text: '기안 양식 안내 (18종)', link: '/approval/forms' },
                  ],
                },
                {
                  text: '결재 진행 및 처리',
                  collapsed: true,
                  items: [
                    { text: '자동 결재선 및 전결 규칙', link: '/approval/route' },
                    { text: '승인 / 반려 / 상신 회수', link: '/approval/action' },
                    { text: '결재 위임 (대결 관리)', link: '/approval/delegation' },
                  ],
                },
                {
                  text: '문서함 및 출력',
                  collapsed: true,
                  items: [
                    { text: '문서함 구분 및 검색', link: '/approval/boxes' },
                    { text: '공람 및 PDF 출력', link: '/approval/pdf-print' },
                  ],
                },
              ],
            },
            {
              text: '대외 공문 관리',
              collapsed: true,
              items: [
                { text: '대외 공문 개요', link: '/official-letter/' },
                { text: '발송 공문 관리', link: '/official-letter/outbound' },
                { text: '수신 공문 관리', link: '/official-letter/inbound' },
              ],
            },
          ],
        },
        {
          text: '프로젝트 관리 시스템',
          items: [
            {
              text: '프로젝트 설정',
              collapsed: true,
              items: [
                { text: '프로젝트 등록', link: '/project/' },
                { text: '차수 타입 설정', link: '/project/types' },
                { text: '유닛 정보 설정', link: '/project/units' },
                { text: '예산 정보 설정', link: '/project/budgets' },
                { text: '분양 조건 설정', link: '/project/settings' },
                { text: '부지 정보 관리', link: '/project/site-manage' },
              ],
            },
            {
              text: '계약 정보 관리',
              collapsed: true,
              items: [
                { text: '계약 등록 조회', link: '/contract/' },
                { text: '계약 상세 관리', link: '/contract/details' },
                { text: '권리 의무 승계', link: '/contract/succession' },
                { text: '계약 해지 관리', link: '/contract/release' },
                { text: '동호 배치 현황', link: '/contract/status' },
              ],
            },
            {
              text: '분양 대행 관리',
              collapsed: true,
              items: [
                { text: '계약 실적 관리', link: '/sales/' },
                { text: '수수료 정산 관리', link: '/sales/settlement' },
                { text: '수수료 지급 관리', link: '/sales/payout' },
                { text: '수수료 정책 관리', link: '/sales/policy' },
                { text: '영업 조직 관리', link: '/sales/organization' },
              ],
            },
            {
              text: '대금 수납 관리',
              collapsed: true,
              items: [
                { text: '납부 내역 관리', link: '/payment/' },
                { text: '건별 납부 관리', link: '/payment/manage' },
                { text: '납부 현황 집계', link: '/payment/status' },
              ],
            },
            {
              text: '고객 고지 관리',
              collapsed: true,
              items: [
                { text: '수납 고지서 출력', link: '/notice/bill' },
                { text: '우편 라벨 관리', link: '/notice/label' },
                { text: 'SMS 발송 관리', link: '/notice/sms' },
                { text: 'MAIL 발송 관리', link: '/notice/mailing' },
              ],
            },
            {
              text: '회계 자금 관리',
              collapsed: true,
              items: [
                { text: '정산 현황 관리', link: '/ledger/status' },
                { text: '거래 내역 관리', link: '/ledger/manage' },
                { text: '운영비 내역 관리', link: '/ledger/imprest' },
              ],
            },
            {
              text: '문서 소송 관리',
              collapsed: true,
              items: [
                { text: '일반 문서 관리', link: '/document/' },
                { text: '소송 문서 관리', link: '/document/legal-docs' },
                { text: '소송 사건 관리', link: '/document/legal-case' },
              ],
            },
          ],
        },
        {
          text: '관리자 매뉴얼',
          items: [
            { text: '회사 정보 관리', link: '/authority/' },
            { text: '권한 설정 관리', link: '/authority/manage' },
            { text: '관리자 페이지', link: '/authority/admin-page' },
            { text: '회사 인장 관리', link: '/authority/company-seal' },
          ],
        },
      ],
      socialLinks: [
        { icon: 'github', link: 'https://github.com/nc2U/ibs' },
        { icon: 'slack', link: 'https://dyibs.slack.com' },
      ],
      editLink: {
        pattern: 'https://github.com/nc2U/ibs/blob/master/app/vue/docs/:path',
        text: 'Edit this page on GitHub',
      },
      footer: {
        message: 'Released under the MIT License.',
        copyright: 'Copyright © 2020-present IBS',
      },
    },
  }),
)
