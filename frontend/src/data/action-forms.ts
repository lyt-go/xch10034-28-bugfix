/**
 * 带参数动作的表单结构。未登记在此处的动作仍按无参数动作直接提交。
 * options 存在时渲染下拉框，否则渲染文本输入框。
 */
export type ActionField = {
  key: string
  label: string
  required?: boolean
  options?: string[]
  placeholder?: string
}

export type ActionFormSchema = {
  title: string
  fields: ActionField[]
}

const orderField: ActionField = { key: '关联工单号', label: '关联工单号', required: true, placeholder: '如 XD-20261205-04' }

export const ACTION_FORMS: Record<string, ActionFormSchema> = {
  // 应急物资（仓管）
  开具交接回执: {
    title: '开具交接回执（区分消耗与过期）',
    fields: [
      orderField,
      { key: '回执类型', label: '回执类型', required: true, options: ['消耗交接', '过期交接'] },
      { key: '开具日期', label: '开具日期', placeholder: '留空取今天，YYYY-MM-DD' },
    ],
  },
  纸件补签登记: {
    title: '纸件补签登记（期限前扫码发出、纸件迟到）',
    fields: [
      { key: '箱号', label: '箱号', required: true, placeholder: '如 ST-04-03' },
      { key: '扫码日期', label: '扫码发出日期', required: true, placeholder: '期限前扫码日期 YYYY-MM-DD' },
      { key: '纸件登记日期', label: '纸件登记日期', placeholder: '留空取今天' },
      { key: '签领凭据', label: '签领凭据', placeholder: '纸件回执编号等' },
    ],
  },
  实领复核: {
    title: '实领复核（未核清箱数另做一次复核）',
    fields: [
      orderField,
      { key: '箱号', label: '箱号', required: true, placeholder: '如 ST-04-03' },
      { key: '复核结果', label: '复核结果', required: true, options: ['复核通过', '复核不通过', '复核超时'] },
      { key: '复核凭据', label: '复核凭据', placeholder: '现场复核单/照片编号等' },
      { key: '复核日期', label: '复核日期', placeholder: '留空取今天' },
    ],
  },
  消耗登记: {
    title: '消耗登记（只认此工单及此次实领箱数）',
    fields: [orderField],
  },
  // 消毒灭源（工单席）
  签领核销: {
    title: '签领核销（凭消耗交接回执入账）',
    fields: [
      orderField,
      { key: '关联回执编号', label: '关联回执编号', required: true, placeholder: '如 HZ-4-XD-20261205-04-消耗' },
    ],
  },
}

export function actionFormSchema(action: string): ActionFormSchema | undefined {
  return ACTION_FORMS[action]
}
