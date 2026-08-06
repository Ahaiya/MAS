import { createRouter, createWebHistory } from 'vue-router'

/**
 * **当前 task 走路由参数，不做隐形全局状态**：`configs/`、`packages/`、`artifacts/`
 * 三处磁盘布局都以 task 分层，界面跟着分层，就不会出现「当前 task 是哪个」这种
 * 散在各页、刷新就丢的隐形状态。
 */
const routes = [
  { path: '/', name: 'tasks', component: () => import('./views/TaskPicker.vue') },
  {
    path: '/t/:task',
    component: () => import('./views/Workspace.vue'),
    props: true,
    children: [
      { path: '', redirect: (to) => `/t/${to.params.task}/rubrics` },
      { path: 'rubrics', name: 'rubrics', component: () => import('./views/RubricsTab.vue'), props: true },
      { path: 'guidance', name: 'guidance', component: () => import('./views/GuidanceTab.vue'), props: true },
      { path: 'materials', name: 'materials', component: () => import('./views/MaterialsTab.vue'), props: true },
      { path: 'review', name: 'review', component: () => import('./views/ReviewListTab.vue'), props: true },
      {
        path: 'review/:submission',
        name: 'review-detail',
        component: () => import('./views/ReviewDetail.vue'),
        props: true,
      },
    ],
  },
]

export const router = createRouter({ history: createWebHistory(), routes })
