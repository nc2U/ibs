<script lang="ts" setup>
import { computed, ref } from 'vue'
import { useComLedger } from '@/store/pinia/comLedger.ts'
import { usePerms } from '@/composables/usePerms'
import { bgLight } from '@/utils/cssMixins'
import BankAccForm from './BankAccForm.vue'
import AlertModal from '@/components/Modals/AlertModal.vue'

const { canGlobal, PERM } = usePerms()
const canComLedgerManage = computed(() => canGlobal(PERM.HQ_LEDGER_MANAGE))

const comBankAcc = ref()
const bankAccAdd = ref(false)

const ledgerStore = useComLedger()
const allComBankList = computed(() => ledgerStore.allComBankList)

const callModal = () => comBankAcc.value?.callModal()

defineExpose({ callModal })
</script>

<template>
  <AlertModal ref="comBankAcc" size="lg">
    <template #header> 본사 거래 계좌 관리</template>
    <template #default>
      <CAccordion class="mb-3">
        <CAccordionItem v-for="bank in allComBankList" :key="bank.pk" :item-key="bank.pk as number">
          <CAccordionHeader>
            {{ `${bank.alias_name}  :: ${bank.number}` }}
          </CAccordionHeader>
          <CAccordionBody class="ps-3">
            <BankAccForm :bank-acc="bank" />
          </CAccordionBody>
        </CAccordionItem>
      </CAccordion>

      <CRow v-if="canComLedgerManage" v-show="bankAccAdd">
        <CCol>
          <h5 class="p-3" :class="bgLight">
            <v-icon icon="mdi-plus-circle" color="primary" class="me-1" />
            계좌 추가
          </h5>
          <BankAccForm @created="bankAccAdd = false" />
        </CCol>
      </CRow>

      <CRow v-if="canComLedgerManage">
        <CCol class="text-end">
          <v-btn
            :prepend-icon="`mdi-${!bankAccAdd ? 'plus' : 'minus'}-circle`"
            variant="text"
            @click="bankAccAdd = !bankAccAdd"
          >
            <template v-slot:prepend>
              <v-icon :color="!bankAccAdd ? 'success' : 'secondary'"></v-icon>
            </template>
            <span v-if="!bankAccAdd">계좌 추가</span>
            <span v-else>추가 취소</span>
          </v-btn>
        </CCol>
      </CRow>
    </template>
    <template #footer></template>
  </AlertModal>
</template>
