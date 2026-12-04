"""Load the same skill catalogue used by normal AstrBot conversations."""

from astrbot.core.resource_settings import selected_members
from astrbot.core.skills.skill_manager import SkillManager, build_skills_prompt
from astrbot.core.star.agent_capabilities import filter_skills


async def load_skill_context(owner, event, persona):
    """Resolve active persona/plugin/workspace skills without selecting a new workflow.

    Args:
        owner: Autonomous runtime.
        event: Current scoped conversation event.
        persona: Selected persona with optional skill allowlist.

    Returns:
        Native skill catalogue prompt and names exposed to the current round.
    """
    config = owner.context.get_config(event.unified_msg_origin)
    settings = dict(config.get("provider_settings", {}))
    settings["plugin_set"] = config.get("plugin_set", ["*"])
    settings["disabled_plugins"] = config.get("disabled_plugins", [])
    runtime = settings.get("computer_use_runtime", "none")
    manager = SkillManager()
    skills = filter_skills(
        manager.list_skills(active_only=True, runtime=runtime, include_same_names=True),
        settings,
    )
    allowed = persona.get("skills")
    explicit = set()
    if allowed is not None:
        selected = set(
            selected_members(allowed, "skill", (skill.resource_ref for skill in skills))
        )
        explicit = {ref.name for ref in selected if not isinstance(ref, str)}
        skills = [
            skill
            for skill in skills
            if skill.resource_ref in selected
            or (skill.name not in explicit and skill.name in selected)
        ]
    if runtime == "local" and allowed != []:
        from astrbot.core.astr_agent_runtime.main_agent.workspace import (
            resolve_workspace_path,
        )

        root = await resolve_workspace_path(event.unified_msg_origin, owner.context)
        merged = {skill.name: skill for skill in skills}
        for skill in manager.list_workspace_skills(root):
            if skill.name not in explicit:
                merged[skill.name] = skill
        skills = [merged[name] for name in sorted(merged)]
    if not skills:
        return "", []
    limitation = (
        "\n当前 AstrBot 未启用 Computer Use，不可仅凭技能路径声称具备 shell/Python 执行权限。"
        if runtime == "none"
        else ""
    )
    return (
        build_skills_prompt(skills)
        + limitation
        + "\n主动回合也必须先按任务匹配已有技能，读取适用技能的说明后沿用已学步骤。不要因为是主动触发就重新探索或改换为其他工作流。技能必须与实际任务及可用工具匹配。",
        [skill.name for skill in skills],
    )
