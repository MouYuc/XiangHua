import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

/**
 * 任务中心面板标题的口径：``activeJobs`` 是 running + queued 的合集，
 * 面板曾用「正在运行 · N」直接报它的长度——排队任务被算成"在跑"，
 * 用户看到 3 个运行中却只有 1 个在动。这里钉住「运行中 / 排队」分开报。
 */
const refs = vi.hoisted(() => ({
  jobs: null as unknown as { value: Array<Record<string, unknown>> },
  open: null as unknown as { value: boolean },
}))

vi.mock('@/composables/useJobs', async () => {
  const { computed, ref } = await import('vue')
  const jobs = ref([] as Array<Record<string, unknown>>)
  const open = ref(false)
  refs.jobs = jobs as { value: Array<Record<string, unknown>> }
  refs.open = open as { value: boolean }
  const activeJobs = computed(() => jobs.value.filter((job) => job.status === 'running' || job.status === 'queued'))
  return {
    useJobs: () => ({
      jobs,
      activeJobs,
      badge: computed(() => activeJobs.value.length),
      open,
      loadFailed: ref(false),
      setOpen: (value: boolean) => { open.value = value },
      refresh: () => Promise.resolve(),
      cancel: () => Promise.resolve(),
    }),
  }
})

vi.mock('@/composables/usePage', () => ({
  usePage: () => ({ setPage: () => {} }),
}))

vi.mock('@/lib/api', () => ({
  api: { get: async () => ({ gpu: { busy: false, holder: null, queue_length: 0 } }) },
}))

import TaskCenter from './TaskCenter.vue'

function job(overrides: Record<string, unknown>) {
  return {
    id: 'job-1',
    kind: 'synthesis',
    status: 'running',
    progress: 0.4,
    stage: '',
    title: '合成 1/1 句',
    cancelable: true,
    updated_at: '2026-12-07 17:20',
    ...overrides,
  }
}

function mountPanel() {
  refs.open.value = true
  return mount(TaskCenter)
}

describe('TaskCenter', () => {
  beforeEach(() => {
    refs.jobs.value = []
    refs.open.value = false
  })

  it('counts running and queued separately in the panel heading', async () => {
    refs.jobs.value = [
      job({ id: 'a', status: 'running' }),
      job({ id: 'b', status: 'queued' }),
      job({ id: 'c', status: 'queued', title: '合成 2/3 句' }),
    ]
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.get('.h').text()).toBe('运行中 1 · 排队 2')
    wrapper.unmount()
  })

  it('omits the queue segment when nothing is queued', async () => {
    refs.jobs.value = [job({ id: 'a', status: 'running' })]
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.get('.h').text()).toBe('运行中 1')
    wrapper.unmount()
  })

  it('does not count finished jobs as active', async () => {
    refs.jobs.value = [job({ id: 'a', status: 'done' }), job({ id: 'b', status: 'failed' })]
    const wrapper = mountPanel()
    await flushPromises()
    expect(wrapper.get('.h').text()).toBe('运行中 0')
    wrapper.unmount()
  })
})
