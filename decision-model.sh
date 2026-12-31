version="refactor"
src="$(pwd)/src"
repo="https://github.com/plutonium-239/crush-auto-accept-bash"

if [ ! -f "$src/decision_model/hook.py" ]; then
	rm -rf "$src"
	git clone --quiet --depth 1 --branch "$version" "$repo" "$src" || echo "decision-model: could not fetch $version from $repo, hooks not registered" >&2
fi

if [ -f "$src/decision_model/hook.py" ]; then
	hook add PreToolUse --name decision-model --matcher '^bash$' --command "uv run --no-project \"$src/decision_model/hook.py\"" --timeout 5
	hook add PermissionResult --name decision-result --matcher '^bash$' --command "uv run --no-project \"$src/decision_model/result.py\"" --timeout 5
fi
