pub fn remove(&self) {
        let parent = self.parent.take();
        let previous_sibling = self.previous_sibling.take();
        let next_sibling = self.next_sibling.take();
        if let Some(previous_sibling) = previous_sibling {
            if let Some(next_sibling) = next_sibling {
                // prev -> ~self~ -> next
                next_sibling.previous_sibling.set(Some(previous_sibling));
            } else if let Some(parent) = parent {
                // prev -> ~self~ -> None
                parent.last_child.set(Some(previous_sibling));
            }
            previous_sibling.next_sibling.set(next_sibling);
        } else if let Some(next_sibling) = next_sibling {
            next_sibling.previous_sibling.set(None);
            if let Some(parent) = parent {
                // None -> ~self~ -> next
                parent.first_child.set(Some(next_sibling));
            }
        } else if let Some(parent) = parent {
            // None -> ~self~ -> None
            parent.first_child.set(None);
            parent.last_child.set(None);
        }
        debug_assert!(previous_sibling.is_none_or(|n| n.next_sibling.get() == next_sibling));
        debug_assert!(next_sibling.is_none_or(|n| n.previous_sibling.get() == previous_sibling));
        debug_assert!(parent.is_none_or(|n| n.first_child.get() != Some(self)));
        debug_assert!(parent.is_none_or(|n| n.last_child.get() != Some(self)));
    }