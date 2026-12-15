import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from acu_learning_prompts import (
    FILM_SPACE_ENV,
    FILM_MAX_NEW_SKILLS,
    FILM_MAX_SKILL_WRITES,
    account_prompt_examples,
    distillation_prompt_for_space,
    film_prompt_cards,
    is_film_space,
    skill_learner_prompt_for_space,
    task_prompt_for_space,
)
from patch_film_multimodal_distillation import build_film_distillation_content


FILM_SPACE_ID = "b938acba-ba53-48ab-8a6e-a148c6b8099c"


class LearningSpacePromptIsolationTest(unittest.TestCase):
    def test_tapnow_only_uses_general_methods(self):
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}):
            for builder in (distillation_prompt_for_space, skill_learner_prompt_for_space):
                original = builder("", FILM_SPACE_ID)
                account = builder("", "ordinary")
                self.assertIn("例如提取纯环境素材", original)
                with patch("learning_budget.trusted", return_value=True):
                    template = builder("", FILM_SPACE_ID)
                    self.assertEqual(account, builder("", "ordinary"))
                    for marker in ("纯环境素材", "水滴", "手机", "道路", "胎痕", "反射", "网格", "亚克力", "雨林"):
                        self.assertNotIn(marker, template)
                    for field in ("review", "transfer_test", "counter_condition", "source_id/quote", "image_id/observation"):
                        self.assertIn(field, template)
                self.assertEqual(original, builder("", FILM_SPACE_ID))

    def test_team_review_covers_experience_mechanism_and_future_transfer(self):
        from acu_learning_prompts import FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT, FILM_DISTILL_TOOL_FUNCTION
        for prompt in (FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT):
            self.assertIn("学习对象包括可泛化的经验、偏好和品味", prompt)
            self.assertIn("transfer_test", prompt)
            self.assertIn("不能只选一句漂亮原话", prompt)
        self.assertIn("review", FILM_DISTILL_TOOL_FUNCTION["parameters"]["properties"]["claims"]["items"]["properties"])

    def test_team_taste_separates_correctness_from_independent_choices(self):
        from acu_learning_prompts import FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT
        self.assertIn("纠正不自动等于品味", FILM_DISTILLATION_PROMPT)
        self.assertIn("两个本来都成立的创作", FILM_DISTILLATION_PROMPT)
        self.assertIn("同一对象不等于同一决策维度", FILM_DISTILLATION_PROMPT)
        self.assertIn("不删除已有来源经验", FILM_SKILL_LEARNER_PROMPT)
        self.assertIn("回答同一选择问题", FILM_SKILL_LEARNER_PROMPT)

    def test_task_recipe_is_not_evidence_of_team_taste(self):
        from acu_learning_prompts import FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT
        self.assertIn("先判断证据性质", FILM_DISTILLATION_PROMPT)
        self.assertIn("不单凭出现对象", FILM_DISTILLATION_PROMPT)
        self.assertIn("单次场景提示词不自动", FILM_SKILL_LEARNER_PROMPT)
        self.assertIn("不能牺牲什么", FILM_SKILL_LEARNER_PROMPT)
    def test_film_review_distinguishes_decision_dimensions_from_unproven_prompt_causes(self):
        from acu_learning_prompts import FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT
        self.assertIn("从修改要求到可复用判断", FILM_DISTILLATION_PROMPT)
        self.assertIn("没看到时不编造", FILM_DISTILLATION_PROMPT)
        self.assertIn("抽象层级以证据为限", FILM_DISTILLATION_PROMPT)
        self.assertIn("Why 区分已知原因、专业解释和未知", FILM_SKILL_LEARNER_PROMPT)

    def test_team_learning_compares_conditional_choices_without_project_partition(self):
        from acu_learning_prompts import FILM_DISTILLATION_PROMPT, FILM_SKILL_LEARNER_PROMPT
        self.assertIn("automatic_team_feedback", FILM_DISTILLATION_PROMPT)
        self.assertNotIn("projectId", FILM_DISTILLATION_PROMPT + FILM_SKILL_LEARNER_PROMPT)
        self.assertIn("新反馈必须对照", FILM_SKILL_LEARNER_PROMPT)
        self.assertIn("待对照案例", FILM_SKILL_LEARNER_PROMPT)
        self.assertIn("film-language-", FILM_SKILL_LEARNER_PROMPT)

    def test_personal_understanding_keeps_choices_without_invented_personality(self):
        from acu_learning_prompts import ACCOUNT_ELEMENTS_PROMPT, ACCOUNT_SKILL_LEARNER_PROMPT
        self.assertIn("不能牺牲什么", ACCOUNT_ELEMENTS_PROMPT)
        self.assertIn("不将基本行为规范包装成用户独有特点", ACCOUNT_ELEMENTS_PROMPT)
        self.assertIn("不因是专名就抹去", ACCOUNT_SKILL_LEARNER_PROMPT)
        self.assertIn("语义相同的重写不算新增学习", ACCOUNT_SKILL_LEARNER_PROMPT)

    def test_film_space_uses_only_film_prompts(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            prompts = (
                task_prompt_for_space("BASE TASK", FILM_SPACE_ID),
                distillation_prompt_for_space("BASE DISTILL", FILM_SPACE_ID),
                skill_learner_prompt_for_space("BASE SKILL", FILM_SPACE_ID),
            )

        for prompt in prompts:
            self.assertNotIn("BASE ", prompt)
            self.assertNotIn("learning_trigger: user_dissatisfaction", prompt)
            self.assertNotIn("ACU Preference Documents", prompt)

    def test_other_spaces_use_independent_chinese_account_prompts(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            prompts = (
                task_prompt_for_space("BASE TASK", "ordinary-space"),
                distillation_prompt_for_space("BASE DISTILL", "ordinary-space"),
                skill_learner_prompt_for_space("BASE SKILL", "ordinary-space"),
            )

        self.assertNotIn("BASE DISTILL", prompts[1])
        self.assertNotIn("BASE SKILL", prompts[2])
        self.assertIn("任务整理 Agent", prompts[0])
        self.assertIn("可迁移", prompts[1])
        self.assertIn("可迁移", prompts[2])
        self.assertIn("中文", prompts[1])
        self.assertIn("中文", prompts[2])
        self.assertNotIn("影视团队", prompts[1])
        self.assertNotIn("影视团队", prompts[2])

    def test_film_prompt_cards_show_only_executed_learning_stages(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            cards = film_prompt_cards()

        self.assertEqual(
            [card["stage"] for card in cards],
            ["distillation", "skill_learner"],
        )
        self.assertTrue(all(card["language"] == "zh-CN" for card in cards))
        self.assertTrue(all(card["content"] for card in cards))
        self.assertTrue(all(card["examples"] for card in cards))
        self.assertEqual(cards[0]["examples"][0]["origin"], "reference_fixture")
        self.assertEqual(
            cards[0]["examples"][0]["material"]["images"][0]["mimeType"],
            "image/jpeg",
        )
        self.assertEqual(cards[0]["examples"][0]["artifact"]["format"], "json")
        self.assertIn("表达目标", cards[0]["content"])
        self.assertIn("可迁移的导演语言原则", cards[0]["content"])
        self.assertNotIn("film-task", {card["id"] for card in cards})

    def test_film_skill_learner_uses_runtime_catalog_and_limits_writes(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            prompt = skill_learner_prompt_for_space("BASE SKILL", FILM_SPACE_ID)

        self.assertIn("当前 Learning Space 实时提供的 Skill catalog", prompt)
        self.assertIn("每次最多更新 3 个", prompt)
        self.assertIn("最多创建 1 个 Skill", prompt)
        self.assertEqual(FILM_MAX_SKILL_WRITES, 3)
        self.assertEqual(FILM_MAX_NEW_SKILLS, 1)
        self.assertIn("不使用预设目录", prompt)
        self.assertNotIn("film-language-lighting", prompt)
        self.assertNotIn("film-language-color", prompt)

    def test_account_prompt_cards_have_text_and_artifact_examples(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            cards = [
                {
                    "examples": account_prompt_examples(stage),
                }
                for stage in ("task", "distillation", "skill_learner")
            ]

        self.assertTrue(all(card["examples"] for card in cards))
        self.assertEqual(cards[0]["examples"][0]["origin"], "reference_fixture")
        self.assertIn("text", cards[0]["examples"][0]["material"])
        self.assertEqual(cards[2]["examples"][0]["artifact"]["format"], "markdown")

    def test_account_prompts_require_portable_preference_abstraction(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            distillation = distillation_prompt_for_space(
                "BASE DISTILL", "ordinary-space"
            )
            learner = skill_learner_prompt_for_space("BASE SKILL", "ordinary-space")

        self.assertIn("任务事实", distillation)
        self.assertIn("用户偏好", distillation)
        self.assertIn("删除一次性名词", distillation)
        self.assertIn("另一项同类工作", distillation)
        self.assertIn("用户选择标准", learner)
        self.assertIn("标题和 description", learner)
        self.assertIn("没有稳定规则时不写入", learner)

    def test_effective_account_task_prompt_is_chinese_and_portable(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            prompt = task_prompt_for_space("IGNORED BASE", "ordinary-space")
        self.assertIn("Private ACU", prompt)
        self.assertIn("用户明确提出的独立请求", prompt)
        self.assertIn("不要在任务整理阶段自行生成偏好", prompt)
        self.assertNotIn("IGNORED BASE", prompt)

    def test_account_preference_writing_keeps_storage_and_result_tool_contracts(self) -> None:
        with patch.dict(os.environ, {FILM_SPACE_ENV: FILM_SPACE_ID}, clear=False):
            failure = distillation_prompt_for_space("BASE DISTILL", "ordinary-space")
            success = distillation_prompt_for_space("successful task", "ordinary-space")
            learner = skill_learner_prompt_for_space("BASE SKILL", "ordinary-space")

        self.assertIn("report_failure_analysis", failure)
        self.assertIn("report_success_analysis", success)
        self.assertIn("skip_learning", failure)
        self.assertIn("不确定性", failure)
        self.assertIn("必要条件", failure)
        self.assertIn("Preference Writer", learner)
        self.assertIn("真实主文件 `SKILL.md`", learner)
        self.assertIn("不要改名或创建另一份主文件", learner)
        self.assertIn("既有 Why", learner)
        self.assertIn("既有 Evidence", learner)
        self.assertIn("每轮最多触及 6 个", learner)
        self.assertIn("最多新建 4 个", learner)

    def test_unconfigured_space_binding_never_selects_film_prompts(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(is_film_space(FILM_SPACE_ID))
            prompt = task_prompt_for_space("BASE TASK", FILM_SPACE_ID)
            self.assertIn("Private ACU", prompt)
            self.assertNotIn("影视团队", prompt)
            self.assertNotIn("BASE TASK", prompt)

    def test_film_distillation_binds_images_to_one_multimodal_message(self) -> None:
        content = build_film_distillation_content(
            "文本证据",
            [
                SimpleNamespace(
                    parts=[
                        SimpleNamespace(
                            type="text",
                            meta=None,
                        ),
                        SimpleNamespace(
                            type="image",
                            meta={
                                "url": "data:image/jpeg;base64,ZmFrZQ==",
                                "detail": "high",
                            },
                        ),
                    ]
                )
            ],
        )

        self.assertIsInstance(content, list)
        self.assertEqual(
            [item["type"] for item in content],
            ["text", "text", "image_url"],
        )
        self.assertEqual(
            content[-1]["image_url"],
            {
                "url": "data:image/jpeg;base64,ZmFrZQ==",
                "detail": "high",
            },
        )

    def test_film_distillation_without_images_keeps_text_input(self) -> None:
        self.assertEqual(
            build_film_distillation_content("文本证据", []),
            "文本证据",
        )


if __name__ == "__main__":
    unittest.main()
