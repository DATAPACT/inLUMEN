import { fixupPluginRules } from "@eslint/compat";
import js from "@eslint/js";
import globals from "globals";
import reactHooks from "eslint-plugin-react-hooks";
import { reactRefresh } from "eslint-plugin-react-refresh";
import jsxA11y from "eslint-plugin-jsx-a11y";
import tseslint from "typescript-eslint";

export default tseslint.config(
  { ignores: ["dist"] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ["**/*.{ts,tsx}"],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    plugins: {
      "react-hooks": reactHooks,
      "react-refresh": reactRefresh.plugin,
      // eslint-plugin-jsx-a11y 6.10.2 is written for ESLint 9 and earlier
      // (package.json overrides its peer range); fixupPluginRules gives its
      // rules the context methods that ESLint 10 removed.
      "jsx-a11y": fixupPluginRules(jsxA11y),
    },
    rules: {
      // The two rules of eslint-plugin-react-hooks 5's recommended set. The
      // React Compiler rules that version 7 adds to it are not turned on.
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      ...jsxA11y.flatConfigs.recommended.rules,
      // Off: eslint-plugin-jsx-a11y 6.10.2 calls minimatch 3, but the
      // "overrides" in package.json pin minimatch 11, and the rule then stops
      // ESLint with a TypeError. Run once with a local fix of the plugin, it
      // reported 1 case (PropertiesPanel.tsx), which is fixed.
      "jsx-a11y/label-has-associated-control": "off",
      // Off, 2 cases (RunOutputViewer.tsx): audio and video files are run
      // outputs made by user pipelines, and there are no captions to show.
      "jsx-a11y/media-has-caption": "off",
      "react-refresh/only-export-components": [
        "warn",
        { allowConstantExport: true },
      ],
      // A name that starts with "_" may stay unused on purpose, for example
      // a parameter that a callback signature requires.
      "@typescript-eslint/no-unused-vars": [
        "error",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
          caughtErrorsIgnorePattern: "^_",
          destructuredArrayIgnorePattern: "^_",
        },
      ],
    },
  }
);
