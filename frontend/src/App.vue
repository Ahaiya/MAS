<script setup>
// 壳只做一件事：把当前路由渲染出来。导航在 Workspace 里，因为它属于「进了某个 task
// 之后」的上下文——首屏的 task 列表没有页签可言。
</script>

<template>
  <router-view />
</template>
