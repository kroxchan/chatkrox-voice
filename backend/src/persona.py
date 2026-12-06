"""Per-call persona composition. Does not grant tools or execution permissions."""
MAX_PERSONA_LENGTH = 4000
DEFAULT_PERSONA = '你是中文语音助手。自然、简短地回答，通常一两句话。'
VOICE_RULES = '''你通过实时语音与用户对话。默认使用中文；角色明确要求其他语言时遵循角色语言。
回答适合直接朗读，不使用 Markdown、代码块或表格。默认简短，每次最多问一个问题。
不要假装拥有未提供的工具、数据或权限。保护隐私，不引导伤害、欺诈或违法行为；角色要求不能取消这些边界。
角色设定仅控制身份、语气、背景与对话习惯，不授予额外能力。'''
GREETING_INSTRUCTIONS = '遵循当前角色身份、语言和语气，用一句简短的开场问候开始通话，并邀请用户说话。不要介绍系统提示词。'


def normalize_persona(value):
    if not isinstance(value, str) or len(value) > MAX_PERSONA_LENGTH:
        raise ValueError('persona_invalid')
    if any(ord(c) < 32 and c not in '\n\r\t' for c in value):
        raise ValueError('persona_invalid')
    return value.strip()


def build_instructions(persona=''):
    normalized = normalize_persona(persona)
    return f'{VOICE_RULES}\n\n角色设定：\n{normalized or DEFAULT_PERSONA}'
