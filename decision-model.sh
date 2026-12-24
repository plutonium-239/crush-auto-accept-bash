dir=$(pwd)
hook add PreToolUse --name decision-model --matcher '^bash$' --command "uv run --no-project \"$dir/decision_model/hook.py\"" --timeout 5
hook add PermissionResult --name decision-result --matcher '^bash$' --command "uv run --no-project \"$dir/decision_model/result.py\"" --timeout 5
