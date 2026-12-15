export interface ContFilter {
  project?: number | null
  order_group?: string
  unit_type?: string
  building?: string
  status?: string
  null_unit?: boolean
  qualification?: string
  is_sup_cont?: 'true' | 'false' | ''
  is_completed?: 'true' | 'false' | ''
  change_type?: string
  ordering?: string
  from_date?: string
  to_date?: string
  search?: string
  page?: number
  limit?: number | ''
}

export type UnitFilter = {
  project: number
  unit_type?: number
  contract?: number
  available?: 'true' | ''
}

export interface OrderGroup {
  pk: number
  project: number
  order_number: number
  sort: '1' | '2' // '조합모집' | '일반분양'
  sort_desc: string
  name: string
  is_default_for_uncontracted: boolean
}

export interface UnitType {
  pk: number
  sort?: '1' | '2' | '3' | '4' | '5' | '6'
  name: string
  color: string
  average_price: number
}

export interface RequiredDocs {
  pk: number
  project: number
  document_type: number
  document_name: string
  sort: 'proof' | 'pledge'
  quantity: number
  require_type: 'required' | 'optional' | 'conditional'
  required: '필수' | '선택' | '조건부 필수'
  description: string
  display_order: number
}

export interface ContractFile {
  pk: number
  file: string
  file_name: string
  file_size: number
  created: string
  creator: { pk: number; username: string }
  cngFile?: File | null
  del?: boolean
  edit?: boolean
}

export interface ContractDocumentFile {
  pk?: number
  contract_document: number
  file: string
  file_name: string
  file_type: string
  file_size: number
  uploaded_date: string
  uploader: { pk: number; username: string } | null
}

export interface ContractDocument {
  pk?: number
  contractor: number
  sort: 'proof' | 'pledge' // from RequiredDocument
  required_document: number
  submitted_quantity: number
  document_name: string // from RequiredDocument
  required_quantity: number // from RequiredDocument
  require_type: 'required' | 'optional' | 'conditional'
  is_complete: boolean
  files: ContractDocumentFile[]
}

export interface ContractorInContract {
  pk: number
  name: string
  birth_date: string | null
  gender: 'M' | 'F' | ''
  qualification: '1' | '2' | '3' | '4'
  qualifi_display: '일반분양' | '미인가' | '인가' | '부적격'
  contractoraddress: AddressInContractor
  contractorcontact: ContractorContact
  status: '1' | '2' | '3' | '4' | '5'
  change_type: '1' | '2' | '3' | '4' | null
  reservation_date: string | null
  contract_date: string | null
  is_active: boolean
  note: string
  has_rrn?: boolean
  rrn_masked?: string
  rrn_legal_basis?: '1' | '2' | '3' | ''
}

export interface Contract {
  pk: number
  project: number
  order_group_sort: '1' | '2' // '조합모집' | '일반분양'
  order_group: number
  unit_type: number | null
  unit_type_desc: UnitType | null
  serial_number: string
  is_active: boolean
  is_completed: boolean
  is_sup_cont: boolean
  sup_cont_date: string | null
  key_unit: KeyUnit | null
  contractprice: ContPrice | null
  contractor: ContractorInContract | null
  payments: Payment[]
  last_paid_order: InstallmentOrder | null
  total_paid: number
  order_group_desc: {
    pk: number
    sort: string
    name: string
  }
  contract_files: ContractFile[]
}

export interface KeyUnit {
  pk: number
  unit_code: string
  houseunit: HouseUnit | null
}

export interface HouseUnit {
  pk: number
  __str__: string
  floor_type: number
}

export interface ContPrice {
  pk: number
  price: number
  price_build: number | null
  price_land: number | null
  price_tax: number | null
}

export interface Contractor {
  pk: number
  contract: number
  name: string
  __str__: string
  birth_date: string | null
  gender: 'M' | 'F' | ''
  qualification: '1' | '2' | '3' | '4' | ''
  qualifi_display: '일반분양' | '미인가조합원' | '인가조합원' | '부적격'
  status: '1' | '2' | '3' | '4' | ''
  status_display: '청약' | '계약' | '변경처리중' | '계약종결'
  change_type: '1' | '2' | '3' | '4' | null
  change_type_display: '해지신청' | '부적격확인' | '승계신청' | '해지통보'
  reservation_date: string | null
  contract_date: string | null
  is_active: boolean
  note: string
  succession: Succession | null
  contractorrelease: number | null
  has_rrn?: boolean
  rrn_masked?: string
  rrn_legal_basis?: '1' | '2' | '3' | ''
}

export interface ContractorRevealResult {
  pk: number
  rrn: string
  rrn_masked: string
  legal_basis: '1' | '2' | '3'
  legal_basis_display: string
}

export interface AddressInContractor {
  pk?: number
  id_zipcode: string
  id_address1: string
  id_address2: string
  id_address3: string
  dm_zipcode: string
  dm_address1: string
  dm_address2: string
  dm_address3: string
}

export interface ContractorAddress {
  pk: number
  contractor: number
  id_zipcode: string
  id_address1: string
  id_address2: string
  id_address3: string
  dm_zipcode: string
  dm_address1: string
  dm_address2: string
  dm_address3: string
  is_current: boolean
  created: string
}

export interface ContractorContact {
  pk: number
  cell_phone: string
  home_phone: string
  other_phone: string
  email: string
}

export interface Payment {
  pk: number
  installment_order: InstallmentOrder
  amount: number
  deal_date: string
  bank_account: number
  trader: string
}

interface InstallmentOrder {
  pk: number
  pay_sort: string
  pay_code?: number
  pay_time: number
  pay_name: string
  str_display: string
}

export interface SalesPrice {
  pk: number
  project: number
  order_group: number
  unit_type: number
  unit_floor_type: number
  price_build: number | null
  price_land: number | null
  price_tax: number | null
  price: number
}

export interface DownPayment {
  pk: number
  project: number
  order_group: number
  unit_type: number
  number_payments: number
  payment_amount: number
}

export interface ConsultationLog {
  pk?: number
  contractor: number
  consultation_date: string
  channel: 'visit' | 'phone' | 'email' | 'sms' | 'kakao' | 'other'
  channel_display: string
  category:
    | 'payment'
    | 'contract'
    | 'change'
    | 'complaint'
    | 'question'
    | 'succession'
    | 'release'
    | 'document'
    | 'etc'
  category_display: string
  title: string
  content: string
  status: '1' | '2' | '3' | '4'
  status_display: string
  priority: 'low' | 'normal' | 'high' | 'urgent'
  priority_display: string
  consultant?: { pk: number; username: string }
  follow_up_required: boolean
  follow_up_note: string
  completion_date: string | null
  is_important: boolean
  created: string
  updated: string
}

export interface ConsultationLogPagination {
  count: number
  next: string | null
  previous: string | null
  results: ConsultationLog[]
}

export interface SubsSummary {
  unit_type: number | null
  num_cont: number
}

export interface ContSummary {
  order_group: number
  unit_type: number
  conts_num: number
  price_sum: number
}

export interface Succession {
  pk?: number
  contract: {
    pk: number
    serial_number: string
  }
  seller: {
    pk: number
    name: string
  }
  buyer: Buyer
  apply_date: string
  trading_date: string
  status: '1' | '2' | '3' | '9' // '1': '신청접수', '2': '변경인가대기','3': '승계완료', '9': '승계취소'
  approval_date: string | null
  note: string
}

export interface Buyer {
  pk?: number
  name: string
  birth_date: string | null
  gender: 'M' | 'F'
  has_rrn?: boolean
  rrn_masked?: string
  rrn_legal_basis?: '1' | '2' | '3' | ''
  contractoraddress: {
    pk?: number
    id_zipcode: string
    id_address1: string
    id_address2: string
    id_address3: string
    dm_zipcode: string
    dm_address1: string
    dm_address2: string
    dm_address3: string
  }
  contractorcontact: {
    pk?: number
    cell_phone: string
    home_phone: string
    other_phone: string
    email: string
  }
}

export interface BuyerForm {
  name: string
  birth_date: string
  gender: 'M' | 'F'
  id_zipcode: string
  id_address1: string
  id_address2: string
  id_address3: string
  dm_zipcode: string
  dm_address1: string
  dm_address2: string
  dm_address3: string
  cell_phone: string
  home_phone: string
  other_phone: string
  email: string
  rrn?: string
  rrn_legal_basis?: '1' | '2' | '3'
}

export interface ContractRelease {
  pk: number
  project: number
  contractor: number
  request_date: string
  __str__?: string
  release_type: '1' | '2' | '3'
  status: '1' | '2' | '3' | '4' | '9'
  refund_amount: number | null
  refund_account_bank: string | null
  refund_account_number: string | null
  refund_account_depositor: string | null
  refund_completion_date: string | null // 환불 완료일
  completion_date: string | null // 해지 확정일
  note: string
}

export interface ContractPaymentPlanItem {
  installment_order: {
    pk: number
    pay_sort: '1' | '2' | '3' | '4' | '5' | '6' | '7'
    pay_code: number
    pay_time: number
    pay_name: string
    alias_name: string | null
    pay_amt: number | null
    pay_ratio: number | null
    pay_due_date: string | null
    days_since_prev: number | null
    is_except_price: boolean
  }
  amount: number
  source: 'calculated' | 'payment_per_installment'
}

export type ContractPaymentPlan = ContractPaymentPlanItem[]

// ContractPrice with cached payment plan types
export interface ContractPriceWithPaymentPlan {
  pk: number
  price: number
  price_build: number | null
  price_land: number | null
  price_tax: number | null
  payment_amounts: Record<string, number> // { "1": 10000000, "2": 30000000, ... }
  calculated: string
  is_cache_valid: boolean
  payment_plan: ContractPricePaymentPlanItem[]
}

export interface ContractPricePaymentPlanItem {
  installment_order: {
    pk: number
    pay_sort: string
    pay_name: string
    pay_time: number
    pay_code: number
    alias_name: string
    pay_due_date: string | null
    extra_due_date: string | null
    days_since_prev: number | null
  }
  amount: number
  due_date: string | null
  source: 'cached' | 'calculated' | 'payment_per_installment'
}
