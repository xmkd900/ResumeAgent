<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowRight, Calendar, Check, Clock, EditPen } from '@element-plus/icons-vue'

import PageHeader from '@/components/PageHeader.vue'
import SectionCard from '@/components/SectionCard.vue'
import { growthApi } from '@/api/growth'
import { SEVERITY_META, VERDICT_META, WEAK_STATUS_META } from '@/constants'

const router = useRouter()

const queue = ref({
  stats: { open: 0, due: 0, resolved: 0, scheduled: 0 },
  fix: [],
  review: [],
  scheduled: [],
  next_review_at: null,
})
const loading = ref(true)
const loadError = ref('')
const resolvedItems = ref([])
const resolvedOpen = ref(false)

const selected = ref(null)
const card = ref(null)
const cardLoading = ref(false)

const drawerOpen = ref(false)
const mode = ref('fix')
const answer = ref('')
const submitting = ref(false)
const result = ref(null)

// 候选题：同一个考点下的所有可用练习，由用户自己挑一道来答
const exercises = ref([])
const exercisesLoading = ref(false)
const activeQuestion = ref(null)
const resultEl = ref(null)
// 候选题默认收起：先让用户看到自己在答什么，再决定要不要换
const pickerOpen = ref(false)

const queueItems = computed(() => [...queue.value.fix, ...queue.value.review])
// 已排期（已修复未到期）单独一组：不算今日待办，但必须能主动再练，
// 否则复查通过后这条会从所有列表消失，用户会以为入口没了
const scheduledOpen = ref(false)

/** 掌握进度：直接用队列里的分组计数，不额外请求接口。
 *  四个阶段是一条单向的路：待修复 → 已排期 → 已掌握。
 *  注意 due（今日复查）也要计入分母，它虽然叫"复查"，但本质是还没掌握完的。 */
const progress = computed(() => {
  const open = queue.value.stats.open || 0
  const due = queue.value.stats.due || 0
  const scheduled = queue.value.stats.scheduled || 0
  const resolved = queue.value.stats.resolved || 0
  const total = open + due + scheduled + resolved
  const pct = (value) => (total ? Math.round((value / total) * 100) : 0)
  // "待办"= 待修复 + 今日到期，两者都是还没掌握的
  const pending = open + due
  return {
    total,
    open,
    due,
    scheduled,
    resolved,
    pending,
    pendingPct: pct(pending),
    scheduledPct: pct(scheduled),
    resolvedPct: pct(resolved),
    resolvedShare: total ? resolved / total : 0,
  }
})

async function loadAll(showLoading = true) {
  if (showLoading) loading.value = true
  loadError.value = ''
  try {
    const [queueData, allData] = await Promise.all([
      growthApi.getQueue(),
      growthApi.listWeakPoints(),
    ])
    queue.value = queueData
    resolvedItems.value = (allData.items || []).filter(
      (item) => item.resolved || item.status === 'resolved',
    )

    // 保留当前选中：提交后这条可能已离开队列（修好→待复查），
    // 若回退到第一条，抽屉里的题面会在用户眼前变成另一条缺口。
    // 已排期的条目也要认，否则复查完再练时会跳回别的题。
    const allItems = [...queueItems.value, ...(queue.value.scheduled || [])]
    const inQueue = selected.value && allItems.find((item) => item.id === selected.value.id)
    const keep = selected.value ? inQueue || selected.value : allItems[0] || null
    selected.value = keep || null
    if (keep) await loadCard(keep.id)
    else card.value = null
  } catch (err) {
    loadError.value = err?.message || '今日队列加载失败，请稍后重试'
  } finally {
    loading.value = false
  }
}

async function loadCard(id) {
  cardLoading.value = true
  try {
    card.value = await growthApi.getGapCard(id)
  } catch {
    card.value = null
  } finally {
    cardLoading.value = false
  }
}

/** 取这个考点下的候选练习；with_content=false 不触发模型讲解。 */
async function loadExercises(id) {
  exercisesLoading.value = true
  try {
    const data = await growthApi.getExercises(id, false)
    exercises.value = data.exercises || []
  } catch {
    exercises.value = []
  } finally {
    exercisesLoading.value = false
  }
}

function selectQuestion(item) {
  if (!item?.question_id) return
  // 已经提交过就先清空，避免"换了题但结果还挂着上一道"
  activeQuestion.value = activeQuestion.value?.question_id === item.question_id ? null : item
  result.value = null
  answer.value = ''
  // 选完就把候选收起来，把题目和输入框让出来
  pickerOpen.value = false
}

function selectItem(item) {
  selected.value = item
  loadCard(item.id)
}

async function openAction(item, kind) {
  if (!item) return
  selected.value = item
  mode.value = kind
  answer.value = ''
  result.value = null
  activeQuestion.value = null
  exercises.value = []
  pickerOpen.value = false
  drawerOpen.value = true
  // 卡片必须是当前这条的：否则抽屉会显示上一条的题，提交却打到新条目
  if (!card.value || card.value.weak_point.id !== item.id) {
    card.value = null
    await loadCard(item.id)
  }
  loadExercises(item.id)
}

function cardReady() {
  if (!card.value || !selected.value) return false
  if (card.value.weak_point.id !== selected.value.id) return false
  if (mode.value === 'review' && !card.value.review_question?.title) return false
  return true
}

async function submit() {
  const point = selected.value
  if (!point) return
  if (!answer.value.trim()) {
    ElMessage.warning('先写下你的回答')
    return
  }
  if (!activeQuestion.value && !cardReady()) {
    ElMessage.warning('题目还没加载完成，请稍候再提交')
    return
  }
  submitting.value = true
  const draft = answer.value
  try {
    let data = null
    if (activeQuestion.value) {
      // 用户自己挑了候选题：已进入复查阶段的走 review（推进记忆曲线），
      // 还在待修复阶段的只走 practice（更新掌握度，不动排期）
      data =
        mode.value === 'review'
          ? await growthApi.submitReview(point.id, {
              answer: draft,
              questionId: activeQuestion.value.question_id,
            })
          : await growthApi.submitPractice(point.id, {
              answer: draft,
              questionId: activeQuestion.value.question_id,
            })
      result.value = { mode: 'practice', ...data }
    } else if (mode.value === 'fix') {
      data = await growthApi.submitFix(point.id, draft)
      result.value = { mode: 'fix', ...data }
    } else {
      data = await growthApi.submitReview(point.id, {
        answer: draft,
        questionId: card.value?.review_question?.question_id ?? null,
      })
      result.value = { mode: 'review', ...data }
    }

    ElMessage.success(resultMessage())
    // 提交后立刻清空输入并把结果滚进视野：否则输入框还留着原文，
    // 用户会以为"根本没提交成功"
    answer.value = ''
    if (data.weak_point) selected.value = data.weak_point
    await nextTick()
    resultEl.value?.scrollIntoView({ behavior: 'smooth', block: 'nearest' })
    await loadAll(false)
  } catch (err) {
    if (err?.status === 409) {
      // 状态被别的操作推进了（例如这条已经修复），对用户来说不是"提交失败"
      ElMessage.info(err.message || '这条状态已变化，已为你刷新队列')
      drawerOpen.value = false
      await loadAll(false)
      return
    }
    ElMessage.error(err?.message || '提交失败，请稍后重试')
  } finally {
    submitting.value = false
  }
}

function resultMessage() {
  const data = result.value
  if (!data) return ''
  if (data.mode === 'practice') {
    const before = Number(data.mastery_before ?? 0)
    const after = Number(data.mastery_after ?? 0)
    const delta = after - before
    return `已记录：掌握度 ${before} → ${after}（${delta >= 0 ? '+' : ''}${delta}）`
  }
  return data.message || (data.gap_covered ? '这条补上了' : '还没补到点上')
}

function pickAgain() {
  result.value = null
  answer.value = ''
  activeQuestion.value = null
}

const resultPillText = computed(() => {
  if (!result.value) return ''
  if (result.value.mode === 'practice') return '已记录'
  return result.value.gap_covered ? '这条补上了' : '还没补到点上'
})

const resultPillTone = computed(() => {
  if (!result.value) return 'pill--soft'
  if (result.value.mode === 'practice') return 'pill--accent'
  return result.value.gap_covered ? 'pill--accent' : 'pill--sev-high'
})

function statusMeta(item) {
  return WEAK_STATUS_META[item?.status] || WEAK_STATUS_META.open
}

function verdictLabel(verdict) {
  return VERDICT_META[verdict]?.label || verdict
}

function shortText(text, limit = 90) {
  const value = (text || '').trim()
  return value.length > limit ? `${value.slice(0, limit)}…` : value
}

function formatDate(value) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return `${date.getMonth() + 1} 月 ${date.getDate()} 日`
}

onMounted(() => loadAll())
</script>

<template>
  <div class="page">
    <PageHeader
      eyebrow="Growth Loop"
      title="成长闭环"
      subtitle="面试暴露的缺口，先补这一句，再按间隔用变体题复查；复查通过才算真正掌握。"
    >
      <template #actions>
        <span v-if="!loading && !loadError" class="pill pill--soft">
          今日 {{ queue.fix.length + queue.review.length }} 项
        </span>
      </template>
    </PageHeader>

    <div class="stats">
      <div class="stat">
        <span class="stat__label">待修复</span>
        <span class="stat__value num">{{ queue.stats.open }}<small>条</small></span>
        <span class="stat__hint">
          {{ queue.stats.open ? '只补缺的那一句，30 秒' : '没有待补的缺口' }}
        </span>
      </div>
      <div class="stat">
        <span class="stat__label">今日复查</span>
        <span class="stat__value num">{{ queue.stats.due }}<small>条</small></span>
        <!-- 这里只说「今天」的事，日期归到「已排期」那一栏，
             否则用户看到日期却在今日队列里找不到入口 -->
        <span class="stat__hint">
          {{ queue.stats.due ? '到期了，用变体题确认没忘' : '今天没有到期的' }}
        </span>
      </div>
      <div class="stat">
        <span class="stat__label">已排期</span>
        <span class="stat__value num">{{ queue.stats.scheduled || 0 }}<small>条</small></span>
        <span class="stat__hint">
          {{
            queue.stats.scheduled
              ? `下次 ${formatDate(queue.next_review_at)}，可随时再练`
              : '修好一条后会排到这里'
          }}
        </span>
      </div>
      <div class="stat">
        <span class="stat__label">已掌握</span>
        <span class="stat__value num">{{ queue.stats.resolved }}<small>条</small></span>
        <span class="stat__hint">按记忆曲线拉长，最长 30 天</span>
      </div>
    </div>

    <!-- 掌握进度：一条单向的路。只在有数据时出现，避免空库时占地方 -->
    <div v-if="progress.total" class="progress">
      <div class="progress__head">
        <p class="progress__title">掌握进度</p>
        <p class="progress__meta">
          共 {{ progress.total }} 条 · 已掌握
          <strong>{{ progress.resolvedPct }}%</strong>
        </p>
      </div>
      <div class="progress__bar" role="img" :aria-label="`掌握进度 ${progress.resolvedPct}%`">
        <span
          v-if="progress.pending"
          class="progress__seg progress__seg--open"
          :style="{ width: `${progress.pendingPct}%` }"
          :title="`未掌握 ${progress.pending} 条（待修复 ${progress.open} + 今日复查 ${progress.due}）`"
        />
        <span
          v-if="progress.scheduled"
          class="progress__seg progress__seg--scheduled"
          :style="{ width: `${progress.scheduledPct}%` }"
          :title="`已排期 ${progress.scheduled} 条`"
        />
        <span
          v-if="progress.resolved"
          class="progress__seg progress__seg--resolved"
          :style="{ width: `${progress.resolvedPct}%` }"
          :title="`已掌握 ${progress.resolved} 条`"
        />
      </div>
      <div class="progress__legend">
        <span><i class="dot dot--warn" />未掌握 {{ progress.pending }}</span>
        <span><i class="dot dot--accent" />已排期 {{ progress.scheduled }}</span>
        <span><i class="dot dot--ok" />已掌握 {{ progress.resolved }}</span>
      </div>
    </div>

    <div class="grid">
      <!-- 主栏：缺口卡。用户真正要做的事是"看懂这条缺什么、怎么补"，
           队列只是选择器，所以放在右侧窄栏 -->
      <SectionCard
        class="span-7"
        title="缺口卡"
        :subtitle="
          selected ? '原题、你当时的原话，以及缺的那一条' : '从右侧队列里选一条开始'
        "
      >
        <p v-if="!selected" class="state">右侧还没有待办；面试后会自动生成缺口卡。</p>
        <p v-else-if="cardLoading" class="state">正在回放原题…</p>
        <p v-else-if="!card" class="state state--error">缺口卡加载失败</p>

        <div v-else class="gapcard">
          <div class="gapcard__top">
            <h3>{{ card.weak_point.topic }}</h3>
            <span class="pill" :class="`pill--status-${statusMeta(card.weak_point).tone}`">
              {{ statusMeta(card.weak_point).label }}
            </span>
          </div>

          <div class="block">
            <p class="block__label">原题</p>
            <p class="block__text">{{ card.source.question || '（这条缺口没有关联原题）' }}</p>
          </div>

          <div v-if="card.source.quote || card.source.answer" class="block block--quote">
            <p class="block__label">你当时的原话</p>
            <p class="block__text">
              {{ shortText(card.source.quote || card.source.answer, 160) }}
            </p>
          </div>

          <div class="block block--gap">
            <p class="block__label">缺的那一条</p>
            <p class="block__text">{{ card.weak_point.gap_point || '未记录具体缺口' }}</p>
          </div>

          <div class="block">
            <p class="block__label">怎么补</p>
            <p class="block__text">{{ card.suggestion }}</p>
          </div>

          <div v-if="card.review_question" class="block">
            <p class="block__label">复查会换一道题</p>
            <p class="block__text">{{ card.review_question.title }}</p>
            <p class="block__meta">
              {{ card.review_question.type }} · {{ card.review_question.difficulty }}
            </p>
          </div>

          <div class="gapcard__foot">
            <span class="gapcard__hint">
              <el-icon><Clock /></el-icon>
              {{
                card.weak_point.next_review_at
                  ? `下次复查 ${formatDate(card.weak_point.next_review_at)}`
                  : statusMeta(card.weak_point).hint
              }}
            </span>
            <el-button
              v-if="card.weak_point.status === 'open'"
              type="primary"
              :icon="EditPen"
              @click="openAction(card.weak_point, 'fix')"
            >
              补这一句
            </el-button>
            <el-button
              v-else-if="card.weak_point.status === 'fixed'"
              type="primary"
              plain
              @click="openAction(card.weak_point, 'review')"
            >
              去复查
            </el-button>
            <span v-else class="pill pill--accent">已掌握</span>
          </div>
        </div>
      </SectionCard>

      <!-- 队列：选择器，放右栏窄一点 -->
      <SectionCard
        class="span-5"
        title="队列"
        subtitle="先修复，再复查；没到期的不会催你"
      >
        <p v-if="loading" class="state">正在整理今天的队列…</p>
        <p v-else-if="loadError" class="state state--error">{{ loadError }}</p>
        <div v-else-if="!queueItems.length && !(queue.scheduled?.length)" class="empty">
          <p class="empty__title">今天没有待办</p>
          <p class="empty__desc">
            完成一场模拟面试后，得分低于 60 的题目会变成「缺口卡」出现在这里；复查到期时也会回到队列。
          </p>
          <el-button type="primary" plain @click="router.push('/interview')">
            去做一场模拟面试
          </el-button>
        </div>

        <template v-else>
          <section v-if="queue.fix.length" class="group">
            <header class="group__head">
              <span class="dot dot--warn" />
              <h3>待修复</h3>
              <span class="group__count">{{ queue.fix.length }}</span>
              <span class="group__hint">补上缺的那一句</span>
            </header>
            <ul class="rows">
              <li
                v-for="item in queue.fix"
                :key="item.id"
                class="row"
                :class="{ 'is-active': selected?.id === item.id }"
                @click="selectItem(item)"
              >
                <div class="row__body">
                  <div class="row__top">
                    <p class="row__topic">{{ item.topic }}</p>
                    <span class="pill" :class="`pill--sev-${item.severity}`">
                      {{ SEVERITY_META[item.severity]?.label }}
                    </span>
                  </div>
                  <p class="row__gap">
                    缺：{{ shortText(item.gap_point || item.last_evidence) }}
                  </p>
                  <p class="row__meta">
                    复发 {{ item.relapse_count }} 次 · 来自{{
                      item.source === 'interview' ? '面试' : '自测'
                    }}
                  </p>
                </div>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click.stop="openAction(item, 'fix')"
                >
                  补这一句
                </el-button>
              </li>
            </ul>
          </section>

          <section v-if="queue.review.length" class="group">
            <header class="group__head">
              <span class="dot dot--accent" />
              <h3>今日复查</h3>
              <span class="group__count">{{ queue.review.length }}</span>
              <span class="group__hint">变体题，不看原文</span>
            </header>
            <ul class="rows">
              <li
                v-for="item in queue.review"
                :key="item.id"
                class="row"
                :class="{ 'is-active': selected?.id === item.id }"
                @click="selectItem(item)"
              >
                <div class="row__body">
                  <div class="row__top">
                    <p class="row__topic">{{ item.topic }}</p>
                    <span class="pill pill--accent">待复查</span>
                  </div>
                  <p class="row__gap">
                    复查重点：{{ shortText(item.gap_point || item.last_evidence) }}
                  </p>
                  <p class="row__meta">
                    第 {{ item.review_stage }} 阶段 · 已复查 {{ item.review_count }} 次
                  </p>
                </div>
                <el-button size="small" plain @click.stop="openAction(item, 'review')">
                  去复查
                </el-button>
              </li>
            </ul>
          </section>
        </template>

        <!-- 已排期：已修复、还没到复查日。不算今日待办，但可以主动再练一遍 -->
        <div v-if="queue.scheduled?.length" class="scheduled">
          <button
            type="button"
            class="resolved__toggle"
            @click="scheduledOpen = !scheduledOpen"
          >
            <el-icon><Calendar /></el-icon>
            已排期 {{ queue.scheduled.length }} 条
            <span>{{ scheduledOpen ? '收起' : '展开' }}</span>
          </button>
          <ul v-if="scheduledOpen" class="rows rows--scheduled">
            <li
              v-for="item in queue.scheduled"
              :key="item.id"
              class="row"
              :class="{ 'is-active': selected?.id === item.id }"
              @click="selectItem(item)"
            >
              <div class="row__body">
                <div class="row__top">
                  <p class="row__topic">{{ item.topic }}</p>
                  <span class="pill">已修复</span>
                </div>
                <p class="row__gap">
                  复查重点：{{ shortText(item.gap_point || item.last_evidence) }}
                </p>
                <p class="row__meta">
                  {{ item.next_review_at ? `下次复查 ${formatDate(item.next_review_at)}` : '未排期' }}
                  · 第 {{ item.review_stage }} 阶段 · 已复查 {{ item.review_count }} 次
                </p>
              </div>
              <el-button size="small" plain @click.stop="openAction(item, 'review')">
                再练一次
              </el-button>
            </li>
          </ul>
        </div>

        <div v-if="resolvedItems.length" class="resolved">
          <button type="button" class="resolved__toggle" @click="resolvedOpen = !resolvedOpen">
            <el-icon><Check /></el-icon>
            已掌握 {{ resolvedItems.length }} 条
            <span>{{ resolvedOpen ? '收起' : '展开' }}</span>
          </button>
          <ul v-if="resolvedOpen" class="resolved__list">
            <li v-for="item in resolvedItems" :key="item.id">
              <span class="resolved__topic">{{ item.topic }}</span>
              <span class="resolved__gap">
                {{ shortText(item.gap_point || item.last_evidence, 48) }}
              </span>
            </li>
          </ul>
        </div>
      </SectionCard>
    </div>

    <el-drawer v-model="drawerOpen" size="520px" :with-header="false" destroy-on-close>
      <div v-if="selected" class="practice">
        <header class="practice__head">
          <button
            class="practice__close"
            type="button"
            aria-label="关闭"
            @click="drawerOpen = false"
          >
            ×
          </button>
          <div class="practice__tags">
            <span class="pill pill--primary">
              {{ activeQuestion ? '自由练习' : mode === 'fix' ? '补一句' : '变体复查' }}
            </span>
            <span class="pill" :class="`pill--status-${statusMeta(selected).tone}`">
              {{ statusMeta(selected).label }}
            </span>
          </div>
          <h2>{{ selected.topic }}</h2>
          <p class="practice__sub">
            {{
              activeQuestion
                ? '你挑了其中一道，答完按整题判卷，只影响掌握度'
                : mode === 'fix'
                  ? '只补缺的那一条，不用重答整道题'
                  : '换了一道题，重点看这条缺口还在不在'
            }}
          </p>
        </header>

        <div class="practice__body">
          <p v-if="cardLoading" class="practice__loading">正在取题…</p>

          <!-- 先说要答什么，再说可以换哪道题。
               之前候选题选择器排在最上面，用户要滑过一屏才看到自己在答什么。 -->

          <!-- 自由练习：用户已从候选题里挑了一道 -->
          <div v-if="activeQuestion" class="block block--target">
            <p class="block__label">当前作答</p>
            <p class="block__text">{{ activeQuestion.title }}</p>
            <button type="button" class="block__reset" @click="selectQuestion(activeQuestion)">
              改回默认题
            </button>
          </div>

          <!-- 补一句：只判这一条缺口 -->
          <div v-else-if="mode === 'fix'" class="block block--gap block--target">
            <p class="block__label">要补的那一点（判卷只看这段）</p>
            <p class="block__text">
              {{ card?.fix_prompt || selected.gap_point || '未记录具体缺口' }}
            </p>
          </div>

          <!-- 变体复查 -->
          <div v-else class="block block--target">
            <p class="block__label">
              复查题
              <span v-if="card?.review_question?.origin === 'rewritten'" class="tag">改写题</span>
            </p>
            <p class="block__text">
              {{ card?.review_question?.title || '题面加载中…' }}
            </p>
            <p v-if="card?.review_question?.reason" class="block__meta">
              {{ card.review_question.reason }}
            </p>
          </div>

          <div
            v-if="!activeQuestion && mode === 'fix' && (card?.source?.quote || card?.source?.answer)"
            class="block block--quote"
          >
            <p class="block__label">上次你是这么说的</p>
            <p class="block__text">
              {{ shortText(card.source.quote || card.source.answer, 200) }}
            </p>
          </div>

          <el-input
            v-model="answer"
            type="textarea"
            :rows="5"
            maxlength="2000"
            show-word-limit
            resize="none"
            :disabled="Boolean(result)"
            :placeholder="
              activeQuestion
                ? '按整题回答，讲清机制、边界和取舍…'
                : mode === 'fix'
                  ? '用 1-3 句话把这一点补上…'
                  : '不看原文，用自己的话讲一遍…'
            "
          />

          <div class="practice__actions">
            <span class="practice__hint">
              {{
                activeQuestion
                  ? '提交后按整题判卷，只更掌握度、不动复习排期'
                  : '判卷只看这一条缺口，不重判整题'
              }}
            </span>
            <el-button
              type="primary"
              :loading="submitting"
              :disabled="Boolean(result) || (!activeQuestion && !cardReady())"
              @click="submit"
            >
              {{
                activeQuestion ? '提交这道题' : mode === 'fix' ? '提交补法' : '提交复查'
              }}
            </el-button>
          </div>

          <div v-if="result" ref="resultEl" class="result">
            <div class="result__head">
              <span class="pill" :class="resultPillTone">{{ resultPillText }}</span>
              <span class="result__verdict">{{ verdictLabel(result.judgement.verdict) }}</span>
            </div>
            <p class="result__message">{{ resultMessage() }}</p>

            <div v-if="result.mode === 'fix'" class="result__diff">
              <div>
                <p class="block__label">上次</p>
                <p class="result__text">
                  {{ shortText(result.before_answer || '（无原话记录）', 120) }}
                </p>
              </div>
              <el-icon class="result__arrow"><ArrowRight /></el-icon>
              <div>
                <p class="block__label">这次</p>
                <p class="result__text">{{ shortText(result.after_answer, 120) }}</p>
              </div>
            </div>

            <p v-if="result.judgement.feedback" class="result__feedback">
              {{ result.judgement.feedback }}
            </p>
            <p v-if="result.weak_point.next_review_at" class="result__next">
              下次复查：{{ formatDate(result.weak_point.next_review_at) }} · 第
              {{ result.weak_point.review_stage }} 阶段
            </p>
            <el-button class="result__again" size="small" @click="pickAgain">
              换一道题继续练
            </el-button>
          </div>

          <!-- 候选题：放到输入框之后。默认收起，想换题时才展开，
               避免一开始就用一屏候选把"要答什么"挤到视口外 -->
          <div v-if="!result && exercises.length" class="picker">
            <button
              type="button"
              class="picker__toggle"
              @click="pickerOpen = !pickerOpen"
            >
              <el-icon><ArrowRight /></el-icon>
              想换一道？这里有 {{ exercises.length }} 道同考点的题
              <span>{{ pickerOpen ? '收起' : '展开' }}</span>
            </button>
            <div v-if="pickerOpen" class="picker__list">
              <button
                v-for="ex in exercises"
                :key="ex.question_id || ex.title"
                type="button"
                class="picker__item"
                :class="{ 'picker__item--active': activeQuestion?.question_id === ex.question_id }"
                @click="selectQuestion(ex)"
              >
                <span class="picker__title">{{ ex.title }}</span>
                <span class="picker__meta">{{ ex.type }} · {{ ex.difficulty }}</span>
              </button>
            </div>
          </div>
        </div>

        <footer class="practice__foot">
          <span class="practice__foot-hint">
            {{
              mode === 'fix'
                ? '通过后 1 天复查，之后按记忆曲线拉长（最长 30 天）'
                : '通过后进入下一间隔；忘了就回到待修复'
            }}
          </span>
          <el-button @click="drawerOpen = false">关闭</el-button>
        </footer>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.practice__loading {
  font-size: 12px;
  color: var(--ink-3);
  padding: 8px 0;
}

.tag {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--surface-2);
  border: 1px solid var(--line);
  font-size: 9.5px;
  font-weight: 600;
  color: var(--ink-3);
  vertical-align: middle;
}
.page {
  display: flex;
  flex-direction: column;
}

.stats {
  display: grid;
  /* 四个指标：待修复 / 今日复查 / 已掌握 / 已排期 */
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 1100px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px 20px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-card);
}

.stat__label {
  font-size: 11.5px;
  color: var(--ink-3);
}

.stat__value {
  font-size: 27px;
  font-weight: 680;
  letter-spacing: -0.035em;
  line-height: 1.2;
  color: var(--ink);
}

.stat__value small {
  margin-left: 3px;
  font-size: 11.5px;
  font-weight: 500;
  color: var(--ink-3);
}

.stat__hint {
  font-size: 10.5px;
  color: var(--ink-4);
}

.grid {
  display: grid;
  grid-template-columns: repeat(12, minmax(0, 1fr));
  gap: 18px;
  margin-top: 18px;
  align-items: start;
}

.span-7 {
  grid-column: span 7;
}

.span-5 {
  grid-column: span 5;
}

.state {
  padding: 18px 0;
  font-size: 12px;
  color: var(--ink-3);
}

.state--error {
  color: #b03e3d;
}

.empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 26px 20px;
  border: 1px dashed var(--line-strong);
  border-radius: 12px;
  background: var(--surface-2);
}

.empty__title {
  font-size: 13px;
  font-weight: 650;
  color: var(--ink);
}

.empty__desc {
  max-width: 460px;
  font-size: 11.5px;
  line-height: 1.7;
  color: var(--ink-3);
}

.group + .group {
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px dashed var(--line);
}

.group__head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.group__head h3 {
  font-size: 12.5px;
  font-weight: 650;
  color: var(--ink);
}

.group__count {
  padding: 0 6px;
  border-radius: 5px;
  background: var(--surface-3);
  font-size: 10.5px;
  color: var(--ink-2);
}

.group__hint {
  margin-left: auto;
  font-size: 10.5px;
  color: var(--ink-4);
}

.dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.dot--warn {
  background: #d8a12c;
}

.dot--accent {
  background: var(--accent);
}

.dot--ok {
  background: #2f9e6e;
}

/* 掌握进度：一条横向堆叠条，四段颜色对应三个阶段 */
.progress {
  margin-top: 16px;
  padding: 14px 18px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius);
  box-shadow: var(--shadow-card);
}

.progress__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 10px;
}

.progress__title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
}

.progress__meta {
  font-size: 11.5px;
  color: var(--ink-3);
}

.progress__meta strong {
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

.progress__bar {
  display: flex;
  height: 8px;
  overflow: hidden;
  border-radius: 999px;
  background: var(--surface-2);
}

.progress__seg {
  height: 100%;
  transition: width 0.3s ease;
}

.progress__seg--open {
  background: #d8a12c;
}

.progress__seg--scheduled {
  background: var(--accent);
  opacity: 0.55;
}

.progress__seg--resolved {
  background: #2f9e6e;
}

.progress__legend {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 10px;
  font-size: 11px;
  color: var(--ink-3);
}

.progress__legend span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

/* 抽屉里"要答什么"的高亮块：放在最上面，视觉上比周边更重 */
.block--target {
  background: var(--surface);
  border: 1px solid var(--accent);
}

.block__reset {
  margin-top: 8px;
  padding: 0;
  border: none;
  background: none;
  font-size: 11px;
  color: var(--accent);
  cursor: pointer;
  text-decoration: underline;
}

.rows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid transparent;
  border-radius: 11px;
  background: var(--surface-2);
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.row:hover {
  border-color: var(--line-strong);
  background: #fff;
}

.row.is-active {
  border-color: #d9d7f7;
  background: #fbfaff;
}

.row__body {
  flex: 1;
  min-width: 0;
}

.row__top {
  display: flex;
  align-items: center;
  gap: 8px;
}

.row__topic {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
}

.row__gap {
  margin-top: 3px;
  font-size: 11.5px;
  line-height: 1.6;
  color: var(--ink-2);
}

.row__meta {
  margin-top: 2px;
  font-size: 10.5px;
  color: var(--ink-4);
}

.pill--sev-high {
  background: var(--danger-soft);
  color: #b03e3d;
}

.pill--sev-medium {
  background: var(--warn-soft);
  color: #96600f;
}

.pill--sev-low {
  background: var(--surface-3);
  color: var(--ink-2);
}

.pill--status-warn {
  background: var(--warn-soft);
  color: #96600f;
}

.pill--status-accent {
  background: var(--accent-soft);
  color: #0b7269;
}

.pill--status-success {
  background: var(--accent-soft);
  color: #0b7269;
}

/* 已排期：已修复未到期。视觉上比今日队列弱一档，避免和待办抢注意力 */
.scheduled {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px dashed var(--line);
}

.rows--scheduled {
  margin-top: 10px;
}

.scheduled .row {
  opacity: 0.88;
}

.resolved {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px dashed var(--line);}

.resolved__toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 0;
  border: none;
  background: none;
  font-size: 11.5px;
  color: var(--ink-3);
  cursor: pointer;
}

.resolved__toggle span {
  margin-left: auto;
  color: var(--ink-4);
}

.resolved__list {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.resolved__list li {
  display: flex;
  align-items: baseline;
  gap: 10px;
  font-size: 11px;
  color: var(--ink-3);
}

.resolved__topic {
  min-width: 120px;
  color: var(--ink-2);
}

.gapcard__top {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.gapcard__top h3 {
  font-size: 15px;
  letter-spacing: -0.02em;
}

.block {
  padding: 10px 12px;
  border-radius: 10px;
  background: var(--surface-2);
  border: 1px solid var(--line);
}

.block + .block {
  margin-top: 8px;
}

.block--quote {
  background: #fbfaff;
  border-color: #e6e3fb;
}

.block--gap {
  background: var(--warn-soft);
  border-color: #f0dcc0;
}

.block__label {
  font-size: 10px;
  font-weight: 650;
  letter-spacing: 0.06em;
  color: var(--ink-4);
  margin-bottom: 4px;
}

.block__text {
  font-size: 12px;
  line-height: 1.7;
  color: var(--ink-2);
}

.block__meta {
  margin-top: 4px;
  font-size: 10px;
  color: var(--ink-4);
}

.picker {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed var(--line);
}

/* 折叠入口：不像主操作，但要让人一眼看到"能换题" */
.picker__toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
  padding: 0;
  border: none;
  background: none;
  font-size: 11.5px;
  color: var(--ink-3);
  text-align: left;
  cursor: pointer;
}

.picker__toggle:hover {
  color: var(--accent);
}

.picker__toggle span {
  margin-left: auto;
  color: var(--accent);
}

.picker__head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.picker__count {
  font-size: 10px;
  color: var(--ink-4);
}

.picker__list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 208px;
  overflow-y: auto;
}

.picker__item {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
  padding: 9px 11px;
  text-align: left;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: var(--surface-2);
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}

.picker__item:hover {
  border-color: var(--accent-line, var(--line));
}

.picker__item--active {
  border-color: var(--accent, #5b5bd6);
  background: #f4f3ff;
}

.picker__title {
  font-size: 12px;
  line-height: 1.5;
  color: var(--ink-1);
}

.picker__meta {
  font-size: 10px;
  color: var(--ink-4);
}

.result__again {
  margin-top: 10px;
}

.gapcard__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 12px;
}

.gapcard__hint {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 10.5px;
  color: var(--ink-4);
}

.practice {
  display: flex;
  flex-direction: column;
  height: 100%;
}

.practice__head {
  position: relative;
  padding: 24px 56px 16px 26px;
  border-bottom: 1px solid var(--line);
  background: linear-gradient(180deg, #fbfaff, #fff);
}

.practice__close {
  position: absolute;
  top: 18px;
  right: 18px;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--surface);
  color: var(--ink-3);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.practice__tags {
  display: flex;
  gap: 6px;
  margin-bottom: 8px;
}

.practice__head h2 {
  font-size: 18px;
  letter-spacing: -0.02em;
}

.practice__sub {
  margin-top: 4px;
  font-size: 11.5px;
  color: var(--ink-3);
}

.practice__body {
  flex: 1;
  overflow-y: auto;
  padding: 20px 26px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.practice__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.practice__hint {
  font-size: 10.5px;
  color: var(--ink-4);
}

.practice__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 26px;
  border-top: 1px solid var(--line);
  background: #fff;
}

.practice__foot-hint {
  font-size: 10.5px;
  color: var(--ink-3);
}

.result {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--surface-2);
}

.result__head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.result__verdict {
  font-size: 10.5px;
  color: var(--ink-4);
}

.result__message {
  margin-top: 8px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--ink-2);
}

.result__diff {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.result__text {
  font-size: 11.5px;
  line-height: 1.7;
  color: var(--ink-2);
}

.result__arrow {
  color: var(--ink-4);
}

.result__feedback {
  margin-top: 8px;
  font-size: 11.5px;
  line-height: 1.7;
  color: var(--ink-3);
}

.result__next {
  margin-top: 6px;
  font-size: 10.5px;
  color: var(--ink-4);
}

@media (max-width: 1080px) {
  .span-7,
  .span-5 {
    grid-column: span 12;
  }
}

@media (max-width: 720px) {
  .stats {
    grid-template-columns: 1fr;
    gap: 10px;
  }

  .stat {
    flex-direction: row;
    align-items: baseline;
    justify-content: space-between;
    flex-wrap: wrap;
    padding: 12px 16px;
  }

  .row {
    flex-wrap: wrap;
  }

  .result__diff {
    grid-template-columns: 1fr;
  }

  .result__arrow {
    display: none;
  }
}
</style>
