import js from "@eslint/js";
import globals from "globals";

export default [
    js.configs.recommended,
    {
        languageOptions: {
            ecmaVersion: "latest",
            sourceType: "module",
            globals: {
                ...globals.browser,
                // 由 index.html / admin.html 的 <script> 載入
                axios: "readonly",
                marked: "readonly",
                DOMPurify: "readonly",
                THREE: "readonly",
                SpriteText: "readonly",
                ForceGraph3D: "readonly",
            },
        },
    },
];
