<template>
  <section class="page" data-module="dispatch">
    <header class="page-head">
      <div>
        <h2>派发回执</h2>
        <p class="page-desc">主审提交派发后生成的回执：逐任务查看领取状态、缺件期间的阻断理由和办理后的建议来源。</p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</p>

    <article v-for="receipt in receipts" :key="receipt.id" class="evidence-card" :data-testid="`receipt-${receipt.id}`">
      <header class="evidence-head">
        <div>
          <strong>{{ receipt.登记编号 }}</strong>
          <span class="tag">{{ receipt.所属合同 }}</span>
          <span class="tag">视图 {{ receipt.证据视图 }}</span>
          <span class="tag" :data-status="receipt.status">{{ receipt.status }}</span>
        </div>
        <div class="page-actions">
          <span class="page-desc">任务 {{ receipt.任务数 }} · 已领取 {{ receipt.已领取 }} · 已办结 {{ receipt.已办结 }}</span>
          <button class="btn" type="button" :data-testid="`receipt-toggle-${receipt.id}`" @click="toggleReceipt(receipt.id)">
            {{ detail[receipt.id] ? '收起明细' : '打开回执明细' }}
          </button>
        </div>
      </header>
      <p class="page-desc">{{ receipt.备注说明 }} · 主审：{{ receipt.负责人 }} · 派发版本 {{ receipt.生效版本 }}</p>

      <div v-if="detail[receipt.id]" class="receipt-detail">
        <div class="table-scroll"><table class="data-table">
          <thead>
            <tr>
              <th>章节段落</th><th>推断类别</th><th>核验状态</th><th>任务状态</th>
              <th>领取状态</th><th>阻断记录</th><th>建议来源</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="task in detail[receipt.id].tasks" :key="task.task_id" :data-testid="`receipt-task-${task.task_id}`">
              <td>{{ task.章节段落 }}</td>
              <td>{{ task.推断类别 }}</td>
              <td>
                <span class="tag" :class="{ 'missing-tag': task.核验状态 !== '可核验' }">{{ task.核验状态 }}</span>
              </td>
              <td>{{ task.任务状态 }}</td>
              <td>
                <template v-if="task.领取状态">
                  {{ task.领取状态.风险条目 }} · {{ task.领取状态.status }} · {{ task.领取状态.负责人 }}
                </template>
                <span v-else>—</span>
              </td>
              <td>
                <ul v-if="task.阻断记录.length" class="block-log">
                  <li v-for="(log, index) in task.阻断记录" :key="index">
                    <span class="log-time">{{ log.time }}</span>{{ log.reason }}
                  </li>
                </ul>
                <span v-else>—</span>
              </td>
              <td>
                <template v-if="task.建议来源">
                  <strong>{{ task.建议来源.登记编号 }}</strong>
                  <p class="page-desc">{{ task.建议来源.说明 }}</p>
                </template>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table></div>

        <section v-if="detail[receipt.id].未生成段落.length" class="missing-panel">
          <h3 class="chapter-title">未生成段落</h3>
          <p v-for="item in detail[receipt.id].未生成段落" :key="item.seq" class="missing-line">
            {{ item.chapter }} §{{ item.seq }} {{ item.title }} —— {{ item.reason }}；{{ item.current_note }}
          </p>
        </section>
      </div>
    </article>

    <p v-if="!receipts.length" class="empty-state">
      暂无派发回执，请先在「证据视图」中提交派发。
    </p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { getEntry, listEntries } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

type BlockLog = { time: string; reason: string }

type ReceiptTask = {
  task_id: number
  登记编号: string
  章节段落: string
  推断类别: string
  核验状态: string
  任务状态: string
  来源版本: string
  领取状态: { 风险条目: string; status: string; 负责人: string; 处置状态: string } | null
  阻断记录: BlockLog[]
  建议来源: { 登记编号: string; 说明: string } | null
}

type MissingParagraph = { chapter: string; seq: string; title: string; reason: string; current_note: string }

type ReceiptDetail = EntryRow & {
  登记编号: string
  所属合同: string
  证据视图: string
  负责人: string
  生效版本: string
  备注说明: string
  任务数: number
  已领取: number
  已办结: number
  tasks: ReceiptTask[]
  未生成段落: MissingParagraph[]
}

const receipts = ref<ReceiptDetail[]>([])
const detail = ref<Record<number, ReceiptDetail>>({})
const errorMessage = ref('')

async function toggleReceipt(id: number) {
  if (detail.value[id]) {
    delete detail.value[id]
    return
  }
  errorMessage.value = ''
  try {
    detail.value[id] = (await getEntry('dispatch', id)) as ReceiptDetail
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回执明细读取失败'
  }
}

async function reload() {
  errorMessage.value = ''
  detail.value = {}
  try {
    const payload = await listEntries('dispatch')
    receipts.value = payload.items as ReceiptDetail[]
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '派发回执读取失败'
  }
}

onMounted(reload)
</script>
