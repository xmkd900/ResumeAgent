/**
 * 历史面试：列表 + 单场对话回看。
 *
 * 数据源就是现有的 `GET /interviews` 与 `GET /interviews/{id}`，
 * 不新增后端接口——面试事实本来就都在 interview_turn 里。
 */
import { ref } from 'vue'
import { ElMessage } from 'element-plus'

import { interviewApi } from '@/api/interviews'

const PAGE_SIZE = 8

export function useInterviewHistory() {
  const items = ref([])
  const total = ref(0)
  const page = ref(0)
  const loading = ref(false)
  const loadingMore = ref(false)
  const error = ref('')

  const detail = ref(null)
  const detailLoading = ref(false)
  const detailOpen = ref(false)

  const hasMore = () => items.value.length < total.value

  async function load(reset = true) {
    if (loading.value || loadingMore.value) return
    const next = reset ? 1 : page.value + 1
    if (reset) loading.value = true
    else loadingMore.value = true
    error.value = ''
    try {
      const data = await interviewApi.listInterviews({ page: next, page_size: PAGE_SIZE })
      const list = data.items || []
      items.value = reset ? list : [...items.value, ...list]
      total.value = Number(data.total) || 0
      page.value = next
    } catch (err) {
      error.value = err?.message || '历史面试加载失败'
    } finally {
      loading.value = false
      loadingMore.value = false
    }
  }

  function loadMore() {
    if (!hasMore()) return
    return load(false)
  }

  async function open(item) {
    if (!item?.id) return
    detailOpen.value = true
    detail.value = null
    detailLoading.value = true
    try {
      detail.value = await interviewApi.getInterview(item.id)
    } catch (err) {
      ElMessage.error(err?.message || '这场面试的对话加载失败')
      detailOpen.value = false
    } finally {
      detailLoading.value = false
    }
  }

  return {
    items,
    total,
    loading,
    loadingMore,
    error,
    detail,
    detailLoading,
    detailOpen,
    hasMore,
    load,
    loadMore,
    open,
  }
}
