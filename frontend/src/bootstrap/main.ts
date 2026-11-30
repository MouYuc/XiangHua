import { createApp } from 'vue'
// 只引入设计令牌 + 本入口自己的最小基线，不引 base.css——引导页是独立入口，
// 避免主应用全局样式串扰（基线见 entry.css：margin/height/box-sizing/纸面色）。
import '@/styles/tokens.css'
import './entry.css'
import BootstrapApp from './BootstrapApp.vue'

createApp(BootstrapApp).mount('#app')
