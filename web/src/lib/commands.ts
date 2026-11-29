/**
 * 斜杠命令：输入框里敲 `/` 弹出的下拉列表。
 *
 * 列表里混着两种东西：
 *
 * - **命令**（`/compaction`、`/goal`）：命令本体就是一条**普通消息**——前端把它
 *   当普通消息发出去，后端认出命令就执行对应动作。所以加新命令不需要新的
 *   接口，只需要在这里加一条，再在后端认出它。
 * - **skill**（`/<skill 名>`）：**不是消息**。选中它只是把这个 skill 勾进
 *   本次对话（勾选的会被钉进上下文），输入框里的文字不动。
 *
 * 后端认哪个命令：见后端 `stupid_code/graph/compaction.py` 的 `COMPACTION_COMMAND`、
 * `stupid_code/graph/goal.py` 的 `GOAL_COMMAND` 和
 * `stupid_code/graph/memory_compact.py` 的 `COMPACT_MEMORY_COMMAND`。两边的字面量
 * 要一致，改一边记得改另一边。
 */
import type { SkillInfo, SkillScope } from '../api/types'

export interface SlashCommand {
  /** 命令本体，含开头的斜杠。发给后端的就是它（skill 除外——skill 不发送） */
  command: string
  /** 下拉列表里的标题 */
  title: string
  /** 一句话说明这个命令干什么 */
  description: string
  /** 命令还是 skill。默认按命令处理 */
  kind?: 'command' | 'skill'
  /** skill 的作用域（只有 kind === 'skill' 时有） */
  scope?: SkillScope
  /**
   * 命令是否带参数（后面跟一段文字）。
   *
   * 带参数的命令**不能精确匹配**：`/goal 把限流做对` 是一条完整消息，
   * 命令本体只是前缀。判定命令消息时按前缀匹配。
   */
  takesArgument?: boolean
}

export const COMPACTION_COMMAND = '/compaction'
/**
 * 压缩命令的字面量。
 *
 * **前后端各有一份，必须一致**：后端 `stupid_code/graph/compaction.py` 的
 * `COMPACTION_COMMAND` 认这条消息是不是压缩请求。前端在「这一轮正在压缩」
 * 的判断里也要用它（发出这条消息时先把提示摆出来）。
 */

export const SLASH_COMMANDS: SlashCommand[] = [
  {
    command: COMPACTION_COMMAND,
    title: '压缩对话历史',
    description: '把之前的对话总结成一段摘要，释放上下文窗口（旧消息会存成文件，需要时还能读回来）',
    kind: 'command',
  },
  {
    command: '/goal',
    title: '设定任务目标',
    description:
      '把这次要做的事当成目标发出去：agent 先读仓库起草验收标准，你审过之后才开工，交付前按标准逐条核验',
    kind: 'command',
    takesArgument: true,
  },
  {
    command: '/compact-memory',
    title: '整理长期记忆',
    description:
      '把用户级记忆里较早的条目合并成摘要，最近的保留原文。写入前会给你看折叠结果并要确认',
    kind: 'command',
  },
]

/**
 * 把一个 skill 变成菜单里的一项。
 *
 * 显示成 `/<skill 名>`——跟通用 code agent 的习惯一致：敲 `/` 就能选技能。
 */
export function skillToMenuItem(skill: SkillInfo): SlashCommand {
  return {
    command: `/${skill.name}`,
    title: skill.name,
    description: skill.description,
    kind: 'skill',
    scope: skill.scope,
  }
}

/**
 * 判断一条消息是不是斜杠命令。
 *
 * 用来把命令渲染成「命令气泡」而不是普通聊天气泡——`/compaction` 显示成一句话
 * 看着像用户在说胡话。
 *
 * **带参数的命令按前缀匹配**：`/goal 把限流做对` 也是一条 `/goal` 命令，
 * 精确匹配会漏掉它（漏掉的后果是它被渲染成普通聊天气泡，而不是命令气泡）。
 */
export function isSlashCommand(content: string): boolean {
  const text = content.trim()
  return SLASH_COMMANDS.some((cmd) => {
    if (cmd.command === text) return true
    if (!cmd.takesArgument) return false
    // 前缀后面必须跟空白：`/goalger` 不是 `/goal` 命令
    return text.startsWith(cmd.command) && /\s/.test(text[cmd.command.length] ?? '')
  })
}
