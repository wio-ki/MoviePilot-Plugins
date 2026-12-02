/**
 * 咔嗒「星游记」台词剧本（按需动态加载，减小 AgentPet 首屏体积）。
 *
 * 每条剧本结构：
 * - by: 署名
 * - segs: [[台词文本, 表情名, 手势名, { fx?: 特效标记, ms?: 停留毫秒 }]]
 */
export const LINES = {
  sun: {
    by: '麦当',
    segs: [
      ['如果黑洞能吞下一百亿个太阳，', 'star', 'chest', { fx: 'sparkle' }],
      ['我就是一百亿零一！', 'wow', 'one', { fx: 'confetti_glow' }],
    ],
  },
  fool: {
    by: '麦当',
    segs: [
      ['如果只有傻瓜才相信梦想，', 'happy', '', {}],
      ['那就叫我大傻瓜吧！', 'wink', 'point', { fx: 'glow2' }],
    ],
  },
  promise: {
    by: '麦当',
    segs: [
      ['约定好的事情，', 'open', '', {}],
      ['就一定要做到啊！', 'happy', 'chop', { fx: 'ring_love' }],
    ],
  },
  fly: {
    by: '熊猫阿姨',
    segs: [
      ['不管你们的梦想有多莫名其妙，', 'wow', '', {}],
      ['把它带好，', 'star', 'hold', {}],
      ['给我高高地飞起来啊！', 'happy', 'sky', { fx: 'confetti12_love' }],
    ],
  },
  miracle: {
    by: '笛亚',
    segs: [
      ['真正相信奇迹的家伙，', 'open', 'hold', {}],
      ['本身就和奇迹一样了不起啊！', 'star', 'one', { fx: 'glow4' }],
    ],
  },
  dawn: {
    by: '麦当',
    segs: [
      ['在没有尽头的黑夜里，', 'open', '', {}],
      ['我就是那个带来黎明的人！', 'star', 'one', { fx: 'glow3_sparkle' }],
    ],
  },
  charge: {
    by: '麦当',
    segs: [
      ['就算是死，', 'open', '', {}],
      ['也要死在冲锋的路上！', 'wow', 'point', { fx: 'clap_kick' }],
    ],
  },
  guard: {
    by: '麦当',
    segs: [
      ['我是不会让你伤害我最重要的伙伴的！', 'star', 'chest', { fx: 'heart_love' }],
    ],
  },
  glory: {
    by: '笛亚',
    segs: [
      ['星学会的荣光，', 'open', 'hold', {}],
      ['不是靠躲藏来延续的！', 'star', 'one', { fx: 'sparkle' }],
    ],
  },
  king: {
    by: '咕咚',
    segs: [
      ['虽然我胆子小，', 'open', '', {}],
      ['但关键时刻，', 'wow', 'chest', {}],
      ['我可是亚亚罗的国王！', 'star', 'point', { fx: 'confetti8' }],
    ],
  },
  crown: {
    by: '咕咚',
    segs: [
      ['真正的国王，', 'open', 'hold', {}],
      ['是不会抛弃自己的子民和朋友的！', 'star', 'chest', { fx: 'ring_love' }],
    ],
  },
  behind: {
    by: '一代米龙',
    segs: [
      ['在我背后，微笑着活下去吧！', 'happy', 'point', { fx: 'heart2' }],
      ['活到那个弱者也能幸福的时代，', 'open', 'hold', {}],
      ['把它漂漂亮亮地画下来。', 'happy', 'kneel', { ms: 3600 }],
    ],
  },
  name: {
    by: '二代米龙',
    segs: [
      ['因为我而跪下的你，我会替你站起来。', 'open', 'kneel', { ms: 3000 }],
      ['绝对不会再让任何人嘲笑你的名字。', 'star', 'one', {}],
      ['记住了，', 'wow', 'point', {}],
      ['我的名字，就是米龙！', 'star', 'chest', { fx: 'sparkle_confetti14' }],
    ],
  },
  order: {
    by: '笛亚',
    segs: [
      ['说什么秩序啊、规则啊，和那些被你嘲笑的人比起来，', 'open', '', { ms: 4200 }],
      ['只有你不敢反抗比自己强的人吧！', 'wow', 'point', { fx: 'kick' }],
    ],
  },
  fear: {
    by: '麦林',
    segs: [
      ['所有人都会有害怕的东西，', 'open', '', {}],
      ['但是感到恐惧就躲起来，', 'open', 'hold', {}],
      ['世界就会变得越来越小。', 'sad', 'kneel', { ms: 3600 }],
    ],
  },
  fire: {
    by: '麦林',
    segs: [
      ['第一道闪电，第一束火苗，', 'wow', '', {}],
      ['让人类进步的所有事情都是从恐惧开始的。', 'open', 'hold', {}],
      ['把最恐怖的地方变成最美丽的风景，', 'star', 'sky', {}],
      ['这才是男人的梦想！', 'happy', 'chest', { fx: 'confetti14_glow_love' }],
    ],
  },
}

export const QUOTE_KEYS = Object.keys(LINES)
