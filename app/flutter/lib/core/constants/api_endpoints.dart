/// IBS 워크스페이스 API 엔드포인트 상수
/// Django _config/urls.py 기준
abstract class ApiEndpoints {
  // ── Auth & Users ──────────────────────────────────
  static const String jwtCreate      = '/api/v1/token/';
  static const String jwtRefresh     = '/api/v1/token/refresh/';
  static const String jwtVerify      = '/api/v1/token/verify/';
  static const String me             = '/api/v1/accounts/users/me/';
  static const String users          = '/api/v1/user/';
  static const String fcmDevice      = '/api/v1/fcm-device/';
  static const String fcmToken       = fcmDevice;
  static const String changePassword = '/api/v1/change-password/';
  static const String passwordReset  = '/api/v1/password-reset/';
  static const String todos          = '/api/v1/todo/';
  static const String todoDetail     = '/api/v1/todo/{id}/';
  static const String todoConvertToIssue = '/api/v1/todo/{id}/convert_to_issue/';

  // ── Project & Workspace ──────────────────────────
  static const String projects               = '/api/v1/issue-project/';
  static const String projectDetail          = '/api/v1/issue-project/{slug}/';
  static const String projectMyProjects      = '/api/v1/issue-project/my_projects/';
  static const String realEstateProjects     = '/api/v1/project/';
  static const String realEstateProjectDetail = '/api/v1/project/{id}/';

  // ── Issue ────────────────────────────────────────────────────────────────
  static const String issues         = '/api/v1/issue/';
  static const String issueDetail    = '/api/v1/issue/{id}/';
  static const String issueComments  = '/api/v1/issue-comment/';
  static const String issueFiles     = '/api/v1/issue-file/';
  static const String issueLogs      = '/api/v1/log-entry/';
  static const String issueStatuses  = '/api/v1/issue-status/';
  static const String codePriorities = '/api/v1/code-priority/';

  // ── Meeting ──────────────────────────────────────
  static const String meetings           = '/api/v1/meeting/';
  static const String meetingDetail      = '/api/v1/meeting/{id}/';
  static const String meetingCategories  = '/api/v1/meeting-category/';
  static const String meetingFiles       = '/api/v1/meeting-file/';
  static const String meetingAiSummarize = '/api/v1/meeting/ai-summarize/';
  static const String members            = '/api/v1/member/';

  // ── Search ───────────────────────────────────────
  static const String issueSearchRun = '/api/v1/issue-search/run/';

  // ── Contract ─────────────────────────────────────
  static const String contracts     = '/api/v1/contract/';

  // ── Ledger ───────────────────────────────────────
  static const String companies            = '/api/v1/company/';
  static const String hqBankAccounts       = '/api/v1/ledger/company-bank-account/';
  static const String hqTransactions       = '/api/v1/ledger/company-transaction/';
  static const String hqBalanceByAccount   = '/api/v1/ledger/company-transaction/balance_by_account/';
  static const String hqMonthlySummary     = '/api/v1/ledger/company-transaction/monthly_summary/';
  static const String projectBankAccounts  = '/api/v1/ledger/project-bank-account/';
  static const String projectTransactions  = '/api/v1/ledger/project-transaction/';
  static const String projectTransactionDetail = '/api/v1/ledger/project-transaction/{id}/';
  static const String projectBalanceByAccount  = '/api/v1/ledger/project-transaction/balance_by_account/';
  static const String projectMonthlyCashflow   = '/api/v1/ledger/project-transaction/monthly_cashflow/';
  static const String projectCompositeTransactionDetail = '/api/v1/ledger/project-composite-transaction/{id}/';
  static const String ledgerPayments       = '/api/v1/ledger/payment/';
  static const String ledgerPaymentDetail  = '/api/v1/ledger/payment/{id}/';
  static const String ledgerAllPayments    = '/api/v1/ledger/all-payment/';
  static const String ledgerPaymentSummary = '/api/v1/ledger/payment-summary/';
  static const String ledgerOverallSummary = '/api/v1/ledger/overall-summary/';

  // ── Company Philosophy ───────────────────────────
  static const String companyPhilosophyCurrent = '/api/v1/company-philosophy/current/';

  // ── Approval ─────────────────────────────────────
  static const String approvalDocCategories    = '/api/v1/approval-doc-category/';
  static const String approvalDocTypes         = '/api/v1/approval-doc-type/';
  static const String approvalDocTypesForDraft = '/api/v1/approval-doc-type/for_draft/';
  static const String approvalDocuments        = '/api/v1/approval-document/';
  static const String approvalDocumentDetail   = '/api/v1/approval-document/{id}/';
  static const String approvalMyPending        = '/api/v1/approval-document/my_pending/';
  static const String approvalMyDrafted        = '/api/v1/approval-document/my_drafted/';
  static const String approvalMyApproved       = '/api/v1/approval-document/my_approved/';
  static const String approvalMyObserved       = '/api/v1/approval-document/my_observed/';
  static const String approvalAllDocuments     = '/api/v1/approval-document/all_documents/';
  static const String approvalMyAssignments    = '/api/v1/approval-document/my_assignments/';
  static const String approvalPreviewRoute     = '/api/v1/approval-document/preview_route/';
  static const String approvalSubmit           = '/api/v1/approval-document/{id}/submit/';
  static const String approvalAct              = '/api/v1/approval-document/{id}/act/';
  static const String approvalCancel           = '/api/v1/approval-document/{id}/cancel/';
  static const String approvalPrintPdf         = '/api/v1/approval-document/{id}/print_pdf/';
  static const String approvalAttachments      = '/api/v1/approval-attachment/';
  static const String approvalDelegations      = '/api/v1/approval-delegation/';
  static const String approvalDelegationDetail = '/api/v1/approval-delegation/{id}/';

  // ── Official Letter (대외 공문 - 발신) ─────────────
  static const String officialLetters           = '/api/v1/official-letter/';
  static const String officialLetterDetail     = '/api/v1/official-letter/{id}/';
  static const String officialLetterDownloadPdf = '/api/v1/official-letter/{id}/download_pdf/';
  static const String officialLetterSubmitApproval = '/api/v1/official-letter/{id}/submit_approval/';
  static const String officialLetterUploadPdf   = '/api/v1/official-letter/{id}/upload_pdf/';

  // ── Inbound Official Letter (대외 공문 - 수신) ───────
  static const String inboundLetters               = '/api/v1/inbound-letter/';
  static const String inboundLetterDetail         = '/api/v1/inbound-letter/{id}/';
  static const String inboundLetterSubmitApproval = '/api/v1/inbound-letter/{id}/submit_approval/';
  static const String inboundLetterAttachments    = '/api/v1/inbound-letter-attachment/';

  // ── App Info & Compliance ────────────────────────
  static const String privacyPolicy = '/privacy/';
  static const String appVersion    = '/api/v1/app-version/';

  /// URL 패턴에서 {id}/{slug} 등을 실제 값으로 치환
  static String resolve(String pattern, Map<String, dynamic> params) {
    var url = pattern;
    params.forEach((key, value) {
      url = url.replaceAll('{$key}', value.toString());
    });
    return url;
  }
}
