import { createRouter, createWebHistory } from 'vue-router'

import Overview from '@/views/Overview.vue'
import WorkbenchView from '@/views/WorkbenchView.vue'
import EvidenceView from '@/views/EvidenceView.vue'
import DispatchView from '@/views/DispatchView.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'overview', component: Overview },
    { path: '/evidence_view', name: 'evidence-view', component: EvidenceView },
    { path: '/dispatch', name: 'dispatch-view', component: DispatchView },
    { path: '/:moduleKey', name: 'module', component: WorkbenchView, props: true },
  ],
})

export default router
