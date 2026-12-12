// Lint rules for the frontend (npm run lint). tsc --strict already checks types and unused code;
// ESLint adds the React hooks rules and the typescript-eslint recommended set, with no formatting rules.
import js from '@eslint/js';
import tseslint from 'typescript-eslint';
import reactHooks from 'eslint-plugin-react-hooks';

export default tseslint.config(
  { ignores: ['dist-demo/**', 'node_modules/**'] },
  js.configs.recommended,
  tseslint.configs.recommended,
  {
    files: ['**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'error',
      // tsc --strict is the type check; the code uses any on purpose where a library's types do not help
      '@typescript-eslint/no-explicit-any': 'off',
      // A leading underscore marks a value left unused on purpose, such as a field split off with ...rest
      '@typescript-eslint/no-unused-vars': ['error', {
        argsIgnorePattern: '^_',
        varsIgnorePattern: '^_',
        destructuredArrayIgnorePattern: '^_',
        caughtErrorsIgnorePattern: '^_',
      }],
    },
  },
  {
    // Screens build their controls from components/common/ (docs/spec/frontend.md, section 4), which alone
    // may use these elements. The browser's own <select> and suggestion popup look different on every
    // system and ignore the dark theme, and the dropdowns add search, custom values and keyboard handling.
    files: ['src/components/**/*.tsx', 'src/App.tsx'],
    ignores: ['src/components/common/**'],
    rules: {
      'no-restricted-syntax': ['error',
        {
          selector: "JSXOpeningElement[name.name='select']",
          message: 'Use SelectDropdown (components/common/SelectDropdown.tsx; variant "panel" in forms and dialogs, "toolbar" in toolbars), not a native <select>.',
        },
        {
          selector: "JSXOpeningElement[name.name='datalist']",
          message: 'Use MultiSelectDropdown (components/common/MultiSelectDropdown.tsx; variant "form", with singleSelect for one value and allowCustomInput for typed names), not a <datalist>.',
        },
        {
          selector: "JSXOpeningElement[name.name=/^(input|TextField)$/] > JSXAttribute[name.name='list']",
          message: 'Use MultiSelectDropdown (components/common/MultiSelectDropdown.tsx; variant "form", with singleSelect for one value and allowCustomInput for typed names), not a text box with list=.',
        },
        {
          // Hidden file inputs opened by a Button and the retention range slider are the only native <input> elements allowed
          selector: "JSXOpeningElement[name.name='input']:not(:has(JSXAttribute[name.name='type'][value.value=/^(file|range)$/]))",
          message: 'Use TextField, Checkbox or Radio (components/common/Field.tsx), not a native <input> (only type="file" and type="range" stay native).',
        },
        {
          selector: "JSXOpeningElement[name.name='textarea']",
          message: 'Use TextArea (components/common/Field.tsx), not a native <textarea>.',
        },
        {
          selector: "JSXOpeningElement[name.name='button']",
          message: 'Use Button, IconButton, RowButton, DisclosureButton (components/common/Button.tsx), or a shared control in components/common/ (ToggleChip, StatusToggle, CollapsibleHeader, FilterPill, ToolbarToggle, MenuItem, SegmentedControl), not a raw <button>.',
        },
        {
          // The browser's delayed title stays only on truncated text, for its full value: an instant
          // tooltip over every cell of a list would flash as the mouse crosses it
          selector: "JSXOpeningElement[name.name=/^[a-z]/]:not(:has(JSXAttribute[name.name='className'][value.value=/\\b(truncate|line-clamp-\\d)\\b/])) > JSXAttribute[name.name='title']",
          message: 'Use Tooltip (components/common/Tooltip.tsx), or the title prop of Button, IconButton, Badge, ToggleChip, StatusToggle, FilterPill or ToolbarToggle, not the browser\'s title tooltip. title stays only on truncated text (a className with truncate or line-clamp), for its full value.',
        },
      ],
    },
  },
);
