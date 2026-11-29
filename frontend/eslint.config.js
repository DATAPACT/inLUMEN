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
      "jsx-a11y": jsxA11y,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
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
