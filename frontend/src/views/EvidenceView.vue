<template>
  <section class="page" data-module="evidence_view">
    <header class="page-head">
      <div>
        <h2>证据视图</h2>
        <p class="page-desc">按合同章节排列自动归类的条款，展开查看原文；主审在此提交派发，生成分段复核任务。</p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" @click="reload">刷新</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" role="alert">{{ errorMessage }}</p>
    <p v-if="successMessage" class="success-text" role="status">{{ successMessage }}</p>

    <article v-for="view in views" :key="view.id" class="evidence-card" :data-testid="`view-${view.id}`">
      <header class="evidence-head">
        <div>
          <strong>{{ view.所属合同 }}</strong>
          <span class="tag">{{ view.登记编号 }}</span>
          <span class="tag">{{ view.合同版本 }}</span>
          <span class="tag" :data-status="view.status">{{ view.status }}</span>
        </div>
        <div class="page-actions">
          <template v-if="view.status === '草稿'">
            <input
              v-model="dispatchRemark[view.id]"
              class="seq-input"
              :data-testid="`dispatch-remark-${view.id}`"
              placeholder="指定段落（如 §1.1、§2.1，留空为整份合同）"
            />
            <button
              class="btn primary"
              type="button"
              :data-testid="`dispatch-${view.id}`"
              @click="submitDispatch(view)"
            >提交派发</button>
          </template>
          <RouterLink v-if="view._dispatch_id" class="btn ghost" to="/dispatch">查看派发回执</RouterLink>
          <button class="btn" type="button" :data-testid="`toggle-${view.id}`" @click="toggleView(view.id)">
            {{ expanded[view.id] ? '收起章节' : '展开章节' }}
          </button>
        </div>
      </header>
      <p class="page-desc">{{ view.备注说明 }} · 负责人：{{ view.负责人 }}</p>

      <div v-if="expanded[view.id]" class="chapter-list">
        <section v-for="chapter in view._chapters" :key="chapter.order" class="chapter">
          <h3 class="chapter-title">{{ chapter.title }}</h3>
          <div v-for="clause in chapter.clauses" :key="clause.seq" class="clause" :class="{ missing: !clause.generated }">
            <button
              class="clause-head"
              type="button"
              :disabled="!clause.generated"
              :data-testid="`clause-${view.id}-${clause.seq}`"
              @click="toggleClause(view.id, clause.seq)"
            >
              <span class="clause-seq">§{{ clause.seq }}</span>
              <span class="clause-name">{{ clause.title }}</span>
              <template v-if="clause.generated">
                <span class="tag category">{{ clause.category }}</span>
                <span class="tag">{{ clause.risk_level }}</span>
                <span class="tag">来源 {{ clause.version }}</span>
                <span v-if="clause.depends_on?.length" class="tag dep">
                  合读引用：§{{ clause.depends_on.join('、§') }}
                </span>
              </template>
              <span v-else class="tag missing-tag">未生成：{{ clause.reason }}</span>
            </button>
            <div v-if="clause.generated && openClause[`${view.id}-${clause.seq}`]" class="clause-body">
              <p class="clause-original" :data-testid="`original-${view.id}-${clause.seq}`">{{ clause.original }}</p>
              <dl class="clause-meta">
                <dt>推断类别</dt><dd>{{ clause.category }}</dd>
                <dt>命中规则</dt><dd>{{ clause.rule_name || '—' }}</dd>
                <dt>证据版本</dt><dd>{{ clause.version }}（可回查）</dd>
              </dl>
            </div>
          </div>
        </section>
      </div>
    </article>

    <p v-if="!views.length" class="empty-state">
      暂无证据视图，请先在「合同登记」中对合同执行「生成证据视图」。
    </p>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { listEntries, runAction } from '@/api/backend-service'
import type { EntryRow } from '@/data/types'

type Clause = {
  seq: string
  title: string
  generated: boolean
  reason?: string
  original?: string
  category?: string
  rule_name?: string
  risk_level?: string
  version?: string
  depends_on?: string[]
}

type Chapter = { order: number; title: string; clauses: Clause[] }

type EvidenceViewRow = EntryRow & {
  所属合同: string
  合同版本: string
  登记编号: string
  负责人: string
  备注说明: string
  _dispatch_id?: number
  _chapters: Chapter[]
}

const views = ref<EvidenceViewRow[]>([])
const expanded = ref<Record<number, boolean>>({})
const openClause = ref<Record<string, boolean>>({})
const dispatchRemark = ref<Record<number, string>>({})
const errorMessage = ref('')
const successMessage = ref('')

function toggleView(id: number) {
  expanded.value[id] = !expanded.value[id]
}

function toggleClause(viewId: number, seq: string) {
  const key = `${viewId}-${seq}`
  openClause.value[key] = !openClause.value[key]
}

async function submitDispatch(view: EvidenceViewRow) {
  errorMessage.value = ''
  successMessage.value = ''
  try {
    const remark = dispatchRemark.value[view.id]?.trim()
    const result = await runAction('evidence_view', Number(view.id), '提交派发', remark || undefined)
    if (!result.ok) throw new Error(result.message)
    successMessage.value = result.message
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '提交派发失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries('evidence_view')
    views.value = payload.items as EvidenceViewRow[]
    for (const view of views.value) {
      if (!(view.id in expanded.value)) expanded.value[view.id] = true
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '证据视图读取失败'
  }
}

onMounted(reload)
</script>
