import React from 'react';

export interface MenuItemProps extends React.ComponentPropsWithRef<'button'> {
  tone?: 'default' | 'danger';
  icon?: React.ReactNode;
}

/**
 * A single action row inside a dropdown or overflow menu (`role="menuitem"`).
 * `className` is for layout only.
 */
export const MenuItem: React.FC<MenuItemProps> = ({
  tone = 'default',
  icon,
  type = 'button',
  className,
  children,
  ...rest
}) => {
  const hoverTone = tone === 'danger' ? 'hover:text-danger-400' : 'hover:text-fg-max';
  const look = `w-full flex items-center gap-2 px-3 py-2 text-left text-fg-soft hover:bg-raised ${hoverTone} cursor-pointer focus-visible:outline-hidden focus-visible:bg-raised`;
  return (
    <button
      type={type}
      role="menuitem"
      className={className ? `${look} ${className}` : look}
      {...rest}
    >
      {icon}
      {children}
    </button>
  );
};
