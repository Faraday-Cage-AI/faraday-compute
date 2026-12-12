<script lang="ts">
    import "../../routes/layout.css";
    import * as Sidebar from "#lib/components/ui/sidebar/index.js";
</script>

<Sidebar.Provider>
    <Sidebar.Root collapsible="icon">
        <Sidebar.Content>
            <Sidebar.Menu>
                <Sidebar.MenuItem>
                    <Sidebar.MenuButton>Overview</Sidebar.MenuButton>
                </Sidebar.MenuItem>
            </Sidebar.Menu>
        </Sidebar.Content>
    </Sidebar.Root>
    <main>
        <Sidebar.Trigger />
    </main>
</Sidebar.Provider>
