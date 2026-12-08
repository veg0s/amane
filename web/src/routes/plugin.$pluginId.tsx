import { Anchor, Center, Group, Loader, Stack, Text, Title } from "@mantine/core";
import { IconArrowLeft, IconExternalLink } from "@tabler/icons-react";
import { createFileRoute, Link } from "@tanstack/react-router";
import { useTranslation } from "react-i18next";
import { usePlugins } from "@/hooks/use-plugins";

export const Route = createFileRoute("/plugin/$pluginId")({
  component: PluginPanelPage,
});

/**
 * 集成类插件自带页面的宿主容器.
 *
 * 页面来自 `/plugin-ui/<id>/<descriptor.ui>`, 同源直出静态文件: 前端是编译产物, 插件无法注入
 * React 组件, 因此这里只做「标题 + 返回 + iframe」。**不要加 `sandbox`**: 带 sandbox 时 iframe
 * 变成 opaque origin, cookie 不随请求发送, `Sec-Fetch-Site` 也会变成 cross-site, 插件页里所有
 * 写请求都会被来源检查拒掉。
 */
function PluginPanelPage() {
  const { pluginId } = Route.useParams();
  const { t } = useTranslation("plugins");
  const plugins = usePlugins();
  const plugin = (plugins.data?.items ?? []).find((item) => item.descriptor.id === pluginId);
  const entry = plugin?.descriptor.ui ?? null;

  if (plugins.isLoading) {
    return (
      <Center h="50vh">
        <Loader size="sm" />
      </Center>
    );
  }

  if (!plugin || !entry) {
    return (
      <Stack gap="md" maw={720} mx="auto">
        <Title order={2}>{t("panelMissingTitle")}</Title>
        <Text c="dimmed">{t("panelMissing")}</Text>
        <Anchor component={Link} to="/plugins" size="sm">
          <Group gap={4} component="span">
            <IconArrowLeft size={14} />
            {t("backToPlugins")}
          </Group>
        </Anchor>
      </Stack>
    );
  }

  const url = `/plugin-ui/${pluginId}/${entry}`;

  return (
    <Stack gap="sm" w="100%">
      <Group justify="space-between" wrap="nowrap">
        <Group gap="xs" wrap="nowrap" style={{ minWidth: 0 }}>
          <Anchor component={Link} to="/plugins" size="sm">
            <Group gap={4} component="span">
              <IconArrowLeft size={14} />
              {t("backToPlugins")}
            </Group>
          </Anchor>
          <Text fw={600} lineClamp={1}>
            {plugin.descriptor.name}
          </Text>
          <Text size="xs" c="dimmed" ff="monospace" lineClamp={1}>
            {plugin.descriptor.id}
          </Text>
        </Group>
        <Anchor href={url} target="_blank" rel="noreferrer" size="sm">
          <Group gap={4} component="span">
            <IconExternalLink size={14} />
            {t("openInNewTab")}
          </Group>
        </Anchor>
      </Group>
      <iframe
        src={url}
        title={plugin.descriptor.name}
        style={{
          display: "block",
          width: "100%",
          // 宿主壳自身有余量: 留出标题行与页面内边距, 让插件页尽量铺满剩余高度.
          height: "calc(100vh - 172px)",
          minHeight: 420,
          border: "1px solid var(--mantine-color-default-border)",
          borderRadius: "var(--mantine-radius-md)",
          background: "transparent",
        }}
      />
    </Stack>
  );
}
